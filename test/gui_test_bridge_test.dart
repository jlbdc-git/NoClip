import 'package:flutter_test/flutter_test.dart';
import 'package:ai_clipper/testing/gui_test_bridge.dart';

void main() {
  group('GUI acceptance bridge is opt-in only', () {
    test('a normal launch never enables the bridge', () {
      expect(guiTestBridgeEnabled(const {}), isFalse);
      expect(guiTestBridgeEnabled(const {'PATH': r'C:\Windows'}), isFalse);
    });

    test('missing, empty or invalid ports stay disabled', () {
      expect(guiTestBridgeEnabled(const {'NOCLIP_GUI_TEST_PORT': ''}), isFalse);
      expect(
          guiTestBridgeEnabled(const {'NOCLIP_GUI_TEST_PORT': 'abc'}), isFalse);
      expect(guiTestBridgeEnabled(const {'NOCLIP_GUI_TEST_PORT': '0'}), isFalse);
      expect(
          guiTestBridgeEnabled(const {'NOCLIP_GUI_TEST_PORT': '70000'}), isFalse);
      expect(guiTestBridgeEnabled(const {'NOCLIP_GUI_TEST_PORT': '-1'}), isFalse);
    });

    test('a valid explicit port enables the bridge', () {
      expect(
          guiTestBridgeEnabled(const {'NOCLIP_GUI_TEST_PORT': '49321'}), isTrue);
    });
  });
}
