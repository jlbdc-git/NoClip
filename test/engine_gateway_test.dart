import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:ai_clipper/engine/engine_gateway.dart';
import 'package:ai_clipper/engine/engine_transport.dart';
import 'package:ai_clipper/engine/protocol.dart';

const String readyLine =
    '{"v":1,"event":"engine.ready","data":{"engine_version":"0.1.0","pid":42}}';

class FakeTransport implements EngineTransport {
  FakeTransport();

  final stdoutController = StreamController<String>.broadcast();
  final stderrController = StreamController<String>.broadcast();
  final exitController = StreamController<int>.broadcast();
  final written = <String>[];
  bool started = false;
  bool killed = false;

  @override
  Future<void> start() async {
    started = true;
  }

  @override
  Stream<String> get stdoutLines => stdoutController.stream;

  @override
  Stream<String> get stderrLines => stderrController.stream;

  @override
  Future<int> get exitCode => exitController.stream.first;

  @override
  Future<void> writeLine(String line) async {
    written.add(line);
  }

  @override
  Future<void> kill() async {
    killed = true;
    if (!exitController.isClosed) exitController.add(0);
  }

  void exitWith(int code) => exitController.add(code);
}

void main() {
  late FakeTransport transport;

  setUp(() {
    transport = FakeTransport();
  });

  Future<RpcEngineGateway> startGateway() async {
    final gateway = RpcEngineGateway(transportFactory: () async => transport);
    final starting = gateway.start();
    await pumpEventQueue();
    transport.stdoutController.add(readyLine);
    await starting;
    return gateway;
  }

  group('lifecycle', () {
    test('start reaches running after engine.ready', () async {
      final gateway = await startGateway();
      expect(transport.started, isTrue);
      expect(gateway.status, EngineStatus.running);
      expect(gateway.lastError, isNull);
      await gateway.stop();
    });

    test('start times out when engine.ready never arrives', () async {
      final gateway = RpcEngineGateway(transportFactory: () async => transport);
      await expectLater(
        gateway.start(),
        throwsA(isA<TimeoutException>()),
      );
      expect(gateway.status, EngineStatus.error);
      expect(transport.killed, isTrue);
    });

    test('stop sends shutdown and transitions to stopped', () async {
      final gateway = await startGateway();
      final stopping = gateway.stop();
      await pumpEventQueue();
      transport.exitWith(0);
      await stopping;
      expect(gateway.status, EngineStatus.stopped);
      expect(
        transport.written.any((line) => line.contains('"shutdown"')),
        isTrue,
      );
    });

    test('unexpected exit triggers restart and recovery', () async {
      final second = FakeTransport();
      final transports = <FakeTransport>[transport, second];
      var index = 0;
      final gateway = RpcEngineGateway(
        transportFactory: () async => transports[index++],
      );
      final starting = gateway.start();
      await pumpEventQueue();
      transport.stdoutController.add(readyLine);
      await starting;

      transport.exitWith(1); // engine crash
      await pumpEventQueue(); // broadcast stream delivers asynchronously
      expect(gateway.status, EngineStatus.restarting);
      await Future<void>.delayed(const Duration(milliseconds: 800));
      second.stdoutController.add(readyLine);
      await pumpEventQueue();
      expect(gateway.status, EngineStatus.running);
      expect(second.started, isTrue);
    });
  });

  group('requests', () {
    test('call matches response by id', () async {
      final gateway = await startGateway();
      final future = gateway.call('ping');
      await pumpEventQueue();
      expect(transport.written, hasLength(1));
      expect(transport.written.first, contains('"method":"ping"'));
      transport.stdoutController
          .add('{"v":1,"id":"r0","ok":true,"result":{"pong":true}}');
      expect(await future, {'pong': true});
    });

    test('error response throws RpcError with engine code', () async {
      final gateway = await startGateway();
      final future = gateway.call('settings.update', params: {'updates': {}});
      await pumpEventQueue();
      transport.stdoutController.add(
        '{"v":1,"id":"r0","ok":false,'
        '"error":{"code":"SETTINGS","message":"updates must be non-empty"}}',
      );
      await expectLater(future, throwsA(predicate<RpcError>((e) {
        return e.code == 'SETTINGS' && e.message.contains('non-empty');
      })));
    });

    test('call when not running throws ENGINE_NOT_RUNNING', () async {
      final gateway = RpcEngineGateway(transportFactory: () async => transport);
      await expectLater(
        gateway.call('ping'),
        throwsA(predicate<RpcError>((e) => e.code == 'ENGINE_NOT_RUNNING')),
      );
    });

    test('timeout surfaces as TIMEOUT and stops waiting', () async {
      final gateway = await startGateway();
      await expectLater(
        gateway.call('slow.method', timeout: const Duration(milliseconds: 80)),
        throwsA(predicate<RpcError>((e) => e.code == 'TIMEOUT')),
      );
      // Late response must not crash or resurrect anything.
      transport.stdoutController
          .add('{"v":1,"id":"r0","ok":true,"result":{"late":true}}');
      await pumpEventQueue();
      expect(gateway.status, EngineStatus.running);
    });

    test('engine exit fails in-flight calls with ENGINE_STOPPED', () async {
      final gateway = await startGateway();
      final future = gateway.call('long.op');
      await pumpEventQueue();
      transport.exitWith(2);
      await expectLater(
        future,
        throwsA(predicate<RpcError>((e) => e.code == 'ENGINE_STOPPED')),
      );
    });
  });

  group('events and logs', () {
    test('events are forwarded on the broadcast stream', () async {
      final gateway = await startGateway();
      final events = <EngineEvent>[];
      final sub = gateway.engineEvents.listen(events.add);
      transport.stdoutController.add(
        '{"v":1,"event":"job.progress","data":{"pct":50}}',
      );
      await pumpEventQueue();
      expect(events, hasLength(1));
      expect(events.first.name, 'job.progress');
      await sub.cancel();
      await gateway.stop();
    });

    test('stderr lines are captured in recentLogs', () async {
      final gateway = await startGateway();
      transport.stderrController.add('2026-10-04 WARN something happened');
      await pumpEventQueue();
      expect(gateway.recentLogs.join('\n'), contains('WARN something happened'));
      await gateway.stop();
    });

    test('malformed stdout line is logged, not fatal', () async {
      final gateway = await startGateway();
      transport.stdoutController.add('this is not json');
      await pumpEventQueue();
      expect(gateway.status, EngineStatus.running);
      expect(gateway.recentLogs.join('\n'), contains('unparseable'));
      await gateway.stop();
    });
  });
}
