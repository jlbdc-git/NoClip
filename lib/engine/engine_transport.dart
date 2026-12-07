import 'dart:async';
import 'dart:convert';
import 'dart:io';

/// Abstracts the engine subprocess so the gateway can be tested with a fake.
abstract class EngineTransport {
  Future<void> start();

  /// Decoded UTF-8 lines from engine stdout (protocol stream).
  Stream<String> get stdoutLines;

  /// Decoded UTF-8 lines from engine stderr (log stream).
  Stream<String> get stderrLines;

  /// Completes when the process exits.
  Future<int> get exitCode;

  Future<void> writeLine(String line);

  /// Forcefully terminate (used when graceful shutdown fails).
  Future<void> kill();
}

/// Serialises writes to a single-subscription sink.
///
/// `Process.stdin` is an `IOSink` whose `flush()` is not safe to overlap:
/// concurrent writes throw "Bad state: StreamSink is bound to a stream",
/// which silently killed every RPC after the first whenever the UI fired a
/// batch of calls (AppState's `Future.wait`). Lines are therefore queued and
/// written one at a time, in submission order.
class SerializedLineWriter {
  SerializedLineWriter(this._write);

  /// Performs one write (and its flush).
  final Future<void> Function(String line) _write;

  Future<void> _chain = Future<void>.value();

  Future<void> write(String line) {
    final previous = _chain;
    final completer = Completer<void>();
    _chain = completer.future;
    return previous.then((_) async {
      try {
        await _write(line);
        completer.complete();
      } catch (error, stackTrace) {
        // Release the queue even on failure so one bad line cannot wedge
        // every later request.
        completer.complete();
        Error.throwWithStackTrace(error, stackTrace);
      }
    });
  }

  /// Completes once every queued write has settled.
  Future<void> get idle => _chain;
}

class EngineLaunchSpec {
  EngineLaunchSpec({
    required this.executable,
    required this.arguments,
    required this.workingDirectory,
    this.environment = const {},
  });

  final String executable;
  final List<String> arguments;
  final String workingDirectory;
  final Map<String, String> environment;
}

class ProcessEngineTransport implements EngineTransport {
  ProcessEngineTransport(this.spec);

  final EngineLaunchSpec spec;
  Process? _process;
  final _stdoutController = StreamController<String>.broadcast();
  final _stderrController = StreamController<String>.broadcast();
  final _exitCompleter = Completer<int>();

  /// Guards stdin against overlapping writes (see [SerializedLineWriter]).
  SerializedLineWriter? _writer;

  @override
  Future<void> start() async {
    final process = await Process.start(
      spec.executable,
      spec.arguments,
      workingDirectory: spec.workingDirectory,
      environment: spec.environment,
    );
    _process = process;
    final stdin = process.stdin;
    _writer = SerializedLineWriter((line) async {
      stdin.writeln(line);
      await stdin.flush();
    });

    process.stdout
        .transform(utf8.decoder)
        .transform(const LineSplitter())
        .listen(
          _stdoutController.add,
          onDone: _stdoutController.close,
        );
    process.stderr
        .transform(utf8.decoder)
        .transform(const LineSplitter())
        .listen(
          _stderrController.add,
          onDone: _stderrController.close,
        );
    unawaited(
      process.exitCode.then((code) {
        if (!_exitCompleter.isCompleted) _exitCompleter.complete(code);
      }),
    );
  }

  @override
  Stream<String> get stdoutLines => _stdoutController.stream;

  @override
  Stream<String> get stderrLines => _stderrController.stream;

  @override
  Future<int> get exitCode => _exitCompleter.future;

  @override
  Future<void> writeLine(String line) {
    final writer = _writer;
    if (writer == null) {
      return Future<void>.error(
          StateError('Engine transport not started'), StackTrace.current);
    }
    return writer.write(line);
  }

  @override
  Future<void> kill() async {
    _process?.kill();
  }
}
