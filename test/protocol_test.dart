import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:ai_clipper/engine/protocol.dart';

void main() {
  group('encodeRequest', () {
    test('produces a single-line JSON object', () {
      final line = encodeRequest('r1', 'ping', {'x': 1});
      expect(line.contains('\n'), isFalse);
      final decoded = jsonDecode(line) as Map<String, dynamic>;
      expect(decoded['v'], protocolVersion);
      expect(decoded['id'], 'r1');
      expect(decoded['method'], 'ping');
      expect(decoded['params'], {'x': 1});
    });
  });

  group('ProtocolMessage.fromLine', () {
    test('parses success response', () {
      final message = ProtocolMessage.fromLine(
        '{"v":1,"id":"r1","ok":true,"result":{"pong":true}}',
      );
      expect(message.isResponse, isTrue);
      expect(message.isEvent, isFalse);
      expect(message.id, 'r1');
      expect(message.ok, isTrue);
      expect(message.result, {'pong': true});
    });

    test('parses error response into RpcError fields', () {
      final message = ProtocolMessage.fromLine(
        '{"v":1,"id":"r2","ok":false,'
        '"error":{"code":"INVALID_PARAMS","message":"bad","details":{"n":1}}}',
      );
      expect(message.ok, isFalse);
      expect(message.error, isNotNull);
      expect(message.error!.code, 'INVALID_PARAMS');
      expect(message.error!.message, 'bad');
      expect(message.error!.details, {'n': 1});
    });

    test('parses event with data defaulting to empty', () {
      final message = ProtocolMessage.fromLine(
        '{"v":1,"event":"engine.ready","data":{"pid":7}}',
      );
      expect(message.isEvent, isTrue);
      expect(message.event, 'engine.ready');
      expect(message.data, {'pid': 7});
      expect(message.event!.isNotEmpty, isTrue);
    });

    test('tolerates null id (parse errors)', () {
      final message = ProtocolMessage.fromLine(
        '{"v":1,"id":null,"ok":false,"error":{"code":"PARSE_ERROR","message":"nope"}}',
      );
      expect(message.id, isNull);
      expect(message.error!.code, 'PARSE_ERROR');
    });

    test('rejects malformed JSON', () {
      expect(() => ProtocolMessage.fromLine('{oops'), throwsFormatException);
    });

    test('rejects non-object lines', () {
      expect(() => ProtocolMessage.fromLine('[1,2]'), throwsFormatException);
    });

    test('rejects unsupported protocol version', () {
      expect(
        () => ProtocolMessage.fromLine('{"v":99,"id":"x","ok":true,"result":{}}'),
        throwsFormatException,
      );
    });
  });
}
