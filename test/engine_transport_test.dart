import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';

import 'package:ai_clipper/engine/engine_transport.dart';

/// Stand-in for the `IOSink` behind `Process.stdin`.
///
/// The real sink is not safe to write concurrently: overlapping `flush()`
/// calls make it throw "Bad state: StreamSink is bound to a stream". This
/// fake reproduces exactly that, so the serialisation in
/// [SerializedLineWriter] is genuinely exercised rather than assumed.
class _StrictSink {
  final lines = <String>[];
  int _inFlight = 0;
  bool failNextWrite = false;

  void writeln(String line) => lines.add(line);

  Future<void> flush() async {
    if (failNextWrite) {
      failNextWrite = false;
      throw StateError('pipe closed');
    }
    _inFlight++;
    if (_inFlight > 1) {
      _inFlight--;
      throw StateError('Bad state: StreamSink is bound to a stream');
    }
    await Future<void>.delayed(const Duration(milliseconds: 1));
    _inFlight--;
  }
}

void main() {
  late _StrictSink sink;
  late SerializedLineWriter writer;

  setUp(() {
    sink = _StrictSink();
    writer = SerializedLineWriter((line) async {
      sink.writeln(line);
      await sink.flush();
    });
  });

  test('concurrent writes never overlap the sink flush', () async {
    // This is the shape of AppState.initialize(): several RPCs fired at once
    // through Future.wait.
    await Future.wait([
      for (var i = 0; i < 25; i++) writer.write('{"v":1,"id":"r$i"}'),
    ]);
    await writer.idle;

    expect(sink.lines, hasLength(25), reason: 'no line may be dropped');
    final ids = sink.lines
        .map((line) => (jsonDecode(line) as Map<String, dynamic>)['id'])
        .toList();
    expect(ids.toSet(), hasLength(25), reason: 'all ids must be distinct');
  });

  test('writes are delivered in submission order', () async {
    final futures = <Future<void>>[];
    for (var i = 0; i < 10; i++) {
      futures.add(writer.write('line-$i'));
    }
    await Future.wait(futures);
    expect(sink.lines, List.generate(10, (i) => 'line-$i'));
  });

  test('a failing write does not wedge the queue', () async {
    final failing = writer.write('boom');
    sink.failNextWrite = true;
    await expectLater(failing, throwsA(isA<StateError>()));

    // Later writes must still go through - the chain must stay alive.
    await writer.write('after');
    expect(sink.lines.last, 'after');
  });

  test('each caller sees only its own failure', () async {
    sink.failNextWrite = true;
    final results = await Future.wait([
      writer.write('first').then<Object?>((_) => 'ok', onError: (Object e) => 'err:$e'),
      writer.write('second').then<Object?>((_) => 'ok', onError: (Object e) => 'err:$e'),
      writer.write('third').then<Object?>((_) => 'ok', onError: (Object e) => 'err:$e'),
    ]);
    expect(results[0], startsWith('err:'));
    expect(results[1], 'ok');
    expect(results[2], 'ok');
  });
}