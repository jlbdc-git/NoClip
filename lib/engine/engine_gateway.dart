import 'dart:async';

import 'package:flutter/foundation.dart';

import 'engine_transport.dart';
import 'protocol.dart';

enum EngineStatus { stopped, starting, running, restarting, error }

/// Client for the local Python engine: process lifecycle, request/response
/// matching over the line protocol, events, restart-on-crash and timeouts.
///
/// Implementations are also Listenable (status changes notify listeners).
abstract class EngineGateway extends ChangeNotifier {
  EngineStatus get status;
  String? get lastError;
  List<String> get recentLogs;
  bool get isRunning;
  Stream<EngineEvent> get engineEvents;

  Future<void> start();
  Future<void> stop();
  Future<void> restart();
  Future<Map<String, dynamic>> call(
    String method, {
    Map<String, dynamic>? params,
    Duration timeout,
  });
}

class EngineEvent {
  EngineEvent(this.name, this.data);

  final String name;
  final Map<String, dynamic> data;

  @override
  String toString() => 'EngineEvent($name)';
}

/// Production gateway backed by a real subprocess transport.
class RpcEngineGateway extends ChangeNotifier implements EngineGateway {
  RpcEngineGateway({
    required this._transportFactory,
    this._maxRestartAttempts = 5,
  });

  final Future<EngineTransport> Function() _transportFactory;
  final int _maxRestartAttempts;

  EngineTransport? _transport;
  StreamSubscription<String>? _stdoutSub;
  StreamSubscription<String>? _stderrSub;
  StreamSubscription<int>? _exitSub;

  final _eventController = StreamController<EngineEvent>.broadcast();
  final _pending = <String, Completer<Map<String, dynamic>>>{};
  final _logs = <String>[];
  int _requestCounter = 0;
  int _restartAttempt = 0;
  bool _desiredRunning = false;
  bool _stopping = false;
  Timer? _restartTimer;

  EngineStatus _status = EngineStatus.stopped;
  String? _lastError;

  @override
  EngineStatus get status => _status;

  @override
  String? get lastError => _lastError;

  @override
  List<String> get recentLogs => List.unmodifiable(_logs);

  @override
  bool get isRunning => _status == EngineStatus.running;

  @override
  Stream<EngineEvent> get engineEvents => _eventController.stream;

  void _setStatus(EngineStatus value, [String? error]) {
    _status = value;
    if (error != null) _lastError = error;
    _appendLog('status -> ${value.name}${error != null ? ' ($error)' : ''}');
    notifyListeners();
  }

  void _appendLog(String line) {
    final stamp = DateTime.now().toIso8601String().substring(11, 19);
    _logs.add('$stamp  $line');
    if (_logs.length > 300) {
      _logs.removeRange(0, _logs.length - 300);
    }
  }

  @override
  Future<void> start() async {
    if (_status == EngineStatus.running || _status == EngineStatus.starting) {
      return;
    }
    _desiredRunning = true;
    _stopping = false;
    _setStatus(EngineStatus.starting);

    final EngineTransport transport;
    try {
      transport = await _transportFactory();
      await transport.start();
    } catch (e) {
      _setStatus(EngineStatus.error, e.toString());
      rethrow;
    }
    _transport = transport;

    _stdoutSub = transport.stdoutLines.listen(
      _onStdoutLine,
      onError: (Object e) => _appendLog('stdout error: $e'),
    );
    _stderrSub = transport.stderrLines.listen(
      _onStderrLine,
      onError: (Object e) => _appendLog('stderr error: $e'),
    );
    _exitSub = transport.exitCode.asStream().listen(_onProcessExit);

    // The engine announces itself with the engine.ready event.
    final EngineEvent ready;
    try {
      ready = await _eventController.stream
          .firstWhere((event) => event.name == 'engine.ready')
          .timeout(const Duration(seconds: 20));
    } catch (e) {
      await transport.kill();
      _setStatus(EngineStatus.error, 'Engine did not become ready: $e');
      rethrow;
    }

    _setStatus(EngineStatus.running);
    _restartAttempt = 0;
    _appendLog(
      'engine ${ready.data['engine_version'] ?? '?'} ready (pid ${ready.data['pid'] ?? '?'})',
    );
  }

  void _onStdoutLine(String line) {
    if (line.trim().isEmpty) return;
    final ProtocolMessage message;
    try {
      message = ProtocolMessage.fromLine(line);
    } on FormatException catch (e) {
      _appendLog('unparseable stdout line: ${e.message}');
      return;
    }
    if (message.isEvent) {
      _eventController.add(EngineEvent(message.event!, message.data ?? const {}));
      return;
    }
    final completer = message.id == null ? null : _pending.remove(message.id);
    if (completer == null) {
      _appendLog('response for unknown request id: ${message.id}');
      return;
    }
    if (message.ok == true) {
      completer.complete(message.result ?? const {});
    } else {
      final error = message.error;
      completer.completeError(
        RpcError(
          error?.code ?? 'UNKNOWN',
          error?.message ?? 'Unknown engine error',
          error?.details,
        ),
      );
    }
  }

  void _onStderrLine(String line) {
    if (line.trim().isEmpty) return;
    _appendLog(line);
  }

  void _onProcessExit(int exitCode) {
    _stdoutSub?.cancel();
    _stderrSub?.cancel();
    _exitSub?.cancel();
    _failAllPending(const RpcError('ENGINE_STOPPED', 'Engine process exited'));

    if (!_desiredRunning) {
      _setStatus(EngineStatus.stopped);
      return;
    }
    if (_stopping) {
      _setStatus(EngineStatus.stopped);
      return;
    }
    if (_restartAttempt >= _maxRestartAttempts) {
      _setStatus(
        EngineStatus.error,
        'Engine exited (code $exitCode) and restart attempts exhausted',
      );
      return;
    }
    _restartAttempt += 1;
    final delay = Duration(milliseconds: 500 * (1 << (_restartAttempt - 1)));
    _setStatus(
      EngineStatus.restarting,
      'Engine exited (code $exitCode); restarting (attempt $_restartAttempt/$_maxRestartAttempts)',
    );
    _restartTimer = Timer(delay, () {
      _status = EngineStatus.stopped; // allow start() to proceed
      start().catchError((Object e) {
        _setStatus(EngineStatus.error, 'Restart failed: $e');
      });
    });
  }

  void _failAllPending(RpcError error) {
    final pending = Map.of(_pending);
    _pending.clear();
    for (final completer in pending.values) {
      if (!completer.isCompleted) completer.completeError(error);
    }
  }

  @override
  Future<void> stop() async {
    _desiredRunning = false;
    _stopping = true;
    _restartTimer?.cancel();
    final transport = _transport;
    if (transport == null) {
      _setStatus(EngineStatus.stopped);
      return;
    }
    try {
      if (isRunning) {
        await writeRequest('shutdown-req-${_requestCounter++}', 'shutdown')
            .timeout(const Duration(seconds: 2), onTimeout: () => <String, dynamic>{});
      }
      await transport.exitCode.timeout(const Duration(seconds: 3));
    } on TimeoutException {
      await transport.kill();
    } catch (_) {
      await transport.kill();
    } finally {
      _transport = null;
    }
  }

  @override
  Future<void> restart() async {
    await stop();
    _restartAttempt = 0;
    _lastError = null;
    await start();
  }

  @override
  Future<Map<String, dynamic>> call(
    String method, {
    Map<String, dynamic>? params,
    Duration timeout = const Duration(seconds: 45),
  }) async {
    if (!isRunning) {
      throw const RpcError('ENGINE_NOT_RUNNING', 'Engine is not running');
    }
    final id = 'r${_requestCounter++}';
    try {
      return await writeRequest(id, method, params: params).timeout(timeout);
    } on TimeoutException {
      _pending.remove(id);
      throw RpcError(
        'TIMEOUT',
        'Engine call "$method" timed out after ${timeout.inSeconds}s',
      );
    }
  }

  Future<Map<String, dynamic>> writeRequest(
    String id,
    String method, {
    Map<String, dynamic>? params,
  }) {
    final completer = Completer<Map<String, dynamic>>();
    _pending[id] = completer;
    final transport = _transport;
    if (transport == null) {
      _pending.remove(id);
      return Future.error(const RpcError('ENGINE_STOPPED', 'Engine transport is gone'));
    }
    transport
        .writeLine(encodeRequest(id, method, params ?? const {}))
        .catchError((Object e) {
      _pending.remove(id);
      if (!completer.isCompleted) {
        completer.completeError(RpcError('WRITE_FAILED', e.toString()));
      }
    });
    return completer.future;
  }

  @override
  void dispose() {
    _restartTimer?.cancel();
    _stdoutSub?.cancel();
    _stderrSub?.cancel();
    _exitSub?.cancel();
    _failAllPending(const RpcError('ENGINE_STOPPED', 'Gateway disposed'));
    _eventController.close();
    final transport = _transport;
    if (transport != null && !_stopping) {
      unawaited(transport.kill());
    }
    super.dispose();
  }
}
