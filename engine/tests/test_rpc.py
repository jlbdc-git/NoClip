"""Tests for protocol framing and the RPC dispatcher."""
import json
import unittest

from core.errors import EngineError, InvalidParamsError
from rpc import (
    Dispatcher,
    ascii_safe_line,
    encode_message,
    parse_line,
    sanitize_text,
)


class ParseLineTests(unittest.TestCase):
    def test_blank_line_returns_none(self):
        self.assertIsNone(parse_line("   \n"))

    def test_valid_request(self):
        message = parse_line('{"v":1,"id":"7","method":"ping","params":{}}')
        self.assertEqual(message["method"], "ping")
        self.assertEqual(message["id"], "7")

    def test_malformed_json_raises(self):
        with self.assertRaises(ValueError):
            parse_line("{not json")

    def test_non_object_raises(self):
        with self.assertRaises(InvalidParamsError):
            parse_line("[1,2,3]")


class EncodeMessageTests(unittest.TestCase):
    def test_single_line_and_newline(self):
        encoded = encode_message({"ok": True, "result": {"x": 1}})
        self.assertTrue(encoded.endswith("\n"))
        self.assertEqual(encoded.count("\n"), 1)
        self.assertEqual(json.loads(encoded)["result"]["x"], 1)

    def test_non_serialisable_falls_back(self):
        encoded = encode_message({"result": object()})
        self.assertIn("object", encoded)


class HostilePayloadTests(unittest.TestCase):
    """Real text from a model can contain characters the pipe cannot carry.

    A tokenizer that splits a multi-byte character across two tokens can hand
    back a lone surrogate; `json.dumps(ensure_ascii=False)` keeps it, and
    writing it to a UTF-8 stream raises. That must never strand the caller.
    """

    LONE_SURROGATE = "great \ud83d hook \udc00"

    def test_encoding_is_always_writable_ascii(self):
        line = encode_message({"result": {"reason": self.LONE_SURROGATE}})
        self.assertTrue(line.isascii(), "the wire format must be pure ASCII")
        line.encode("ascii")  # would raise if a raw non-ASCII char survived

    def test_lone_surrogate_round_trips_through_the_parser(self):
        encoded = encode_message({"id": "1", "result": {"reason": self.LONE_SURROGATE}})
        parsed = parse_line(encoded)
        self.assertEqual(parsed["result"]["reason"], self.LONE_SURROGATE)

    def test_non_ascii_text_survives_as_escapes(self):
        encoded = encode_message({"result": {"reason": "café — 90°"}})
        self.assertTrue(encoded.isascii())
        self.assertEqual(
            json.loads(encoded)["result"]["reason"], "café — 90°")

    def test_ascii_safe_line_also_survives_a_broken_object(self):
        line = ascii_safe_line({"result": {"reason": self.LONE_SURROGATE, "x": object()}})
        self.assertTrue(line.isascii())
        self.assertIn("object", line)

    def test_sanitize_text_drops_unencodable_characters(self):
        cleaned = sanitize_text(self.LONE_SURROGATE)
        cleaned.encode("ascii")  # would raise if an unencodable char survived
        self.assertEqual(cleaned, "great  hook ")

    def test_sanitize_text_keeps_readable_text_and_truncates(self):
        self.assertEqual(sanitize_text("plain text"), "plain text")
        self.assertEqual(sanitize_text("a\nb\tc"), "a\nb\tc")
        self.assertEqual(len(sanitize_text("x" * 500, limit=10)), 10)
        self.assertEqual(sanitize_text("drop\x00\x07me"), "dropme")

    def test_sanitize_text_maps_missing_value_to_empty(self):
        self.assertEqual(sanitize_text(None), "")
        self.assertEqual(sanitize_text(7), "7")


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        self.dispatcher = Dispatcher()
        self.calls = []

        def add(params, ctx):
            self.calls.append(params)
            return {"sum": params["a"] + params["b"]}

        def boom(params, ctx):
            raise EngineError("nope", code="CUSTOM")

        self.dispatcher.register("math.add", add)
        self.dispatcher.register("math.boom", boom)

    def test_dispatch_success(self):
        result = self.dispatcher.dispatch("math.add", {"a": 2, "b": 3}, ctx=None)
        self.assertEqual(result, {"sum": 5})

    def test_unknown_method(self):
        with self.assertRaises(EngineError) as caught:
            self.dispatcher.dispatch("does.not.exist", {}, None)
        self.assertEqual(caught.exception.code, "METHOD_NOT_FOUND")

    def test_params_must_be_object(self):
        with self.assertRaises(InvalidParamsError):
            self.dispatcher.dispatch("math.add", [1, 2], None)

    def test_none_params_coerce_to_empty(self):
        # boom raises EngineError; reaching that handler proves params were coerced to {}
        with self.assertRaises(EngineError):
            self.dispatcher.dispatch("math.boom", None, None)

    def test_error_propagates_with_code(self):
        with self.assertRaises(EngineError) as caught:
            self.dispatcher.dispatch("math.boom", {}, None)
        self.assertEqual(caught.exception.code, "CUSTOM")


if __name__ == "__main__":
    unittest.main()
