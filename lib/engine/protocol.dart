/// Line protocol shared with the Python engine (see docs/ENGINE_PROTOCOL.md).
///
/// One JSON object per line:
///   request  {"v":1,"id":"r1","method":"ping","params":{}}
///   response {"v":1,"id":"r1","ok":true,"result":{...}}
///   error    {"v":1,"id":"r1","ok":false,"error":{"code":"...","message":"..."}}
///   event    {"v":1,"event":"engine.ready","data":{...}}
library;

import 'dart:convert';

const int protocolVersion = 1;

class RpcError implements Exception {
  const RpcError(this.code, this.message, [this.details]);

  final String code;
  final String message;
  final Map<String, dynamic>? details;

  @override
  String toString() => 'RpcError($code): $message';
}

/// A decoded protocol line. Exactly one of [isEvent]/[isResponse] is true.
class ProtocolMessage {
  ProtocolMessage._({
    this.id,
    this.ok,
    this.result,
    this.error,
    this.event,
    this.data,
  });

  factory ProtocolMessage.fromLine(String line) {
    final dynamic decoded;
    try {
      decoded = jsonDecode(line);
    } on FormatException catch (e) {
      throw FormatException('Invalid protocol JSON: ${e.message}');
    }
    if (decoded is! Map<String, dynamic>) {
      throw const FormatException('Protocol line is not a JSON object');
    }
    if (decoded['v'] != protocolVersion) {
      throw FormatException('Unsupported protocol version: ${decoded['v']}');
    }
    if (decoded['event'] is String) {
      return ProtocolMessage._(
        event: decoded['event'] as String,
        data: (decoded['data'] as Map<String, dynamic>?) ?? const {},
      );
    }
    final dynamic rawError = decoded['error'];
    RpcError? error;
    if (rawError is Map) {
      error = RpcError(
        (rawError['code'] ?? 'UNKNOWN').toString(),
        (rawError['message'] ?? 'Unknown engine error').toString(),
        rawError['details'] is Map
            ? Map<String, dynamic>.from(rawError['details'] as Map)
            : null,
      );
    }
    return ProtocolMessage._(
      id: decoded['id']?.toString(),
      ok: decoded['ok'] is bool ? decoded['ok'] as bool : null,
      result: decoded['result'] is Map<String, dynamic>
          ? decoded['result'] as Map<String, dynamic>
          : const {},
      error: error,
    );
  }

  final String? id;
  final bool? ok;
  final Map<String, dynamic>? result;
  final RpcError? error;
  final String? event;
  final Map<String, dynamic>? data;

  bool get isEvent => event != null;
  bool get isResponse => event == null && ok != null;
}

String encodeRequest(String id, String method, Map<String, dynamic> params) {
  return jsonEncode({
    'v': protocolVersion,
    'id': id,
    'method': method,
    'params': params,
  });
}
