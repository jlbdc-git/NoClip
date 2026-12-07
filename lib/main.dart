import 'package:flutter/material.dart';
import 'package:media_kit/media_kit.dart';

import 'app.dart';
import 'engine/engine_gateway.dart';
import 'engine/engine_transport.dart';
import 'engine/launch.dart';
import 'state/app_state.dart';
import 'testing/gui_test_bridge.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  // Real Windows video playback for the review studio (media_kit, bundled
  // FFmpeg libs — no extra native installs).
  MediaKit.ensureInitialized();
  final resolver = EngineLaunchResolver();
  final gateway = RpcEngineGateway(
    transportFactory: () async {
      final spec = await resolver.resolve();
      return ProcessEngineTransport(spec);
    },
  );
  final appState = AppState(gateway: gateway);
  runApp(AiClipperApp(appState: appState));
  // Acceptance-only: inert unless NOCLIP_GUI_TEST_PORT is set (see
  // lib/testing/gui_test_bridge.dart). A normal launch opens no socket.
  if (guiTestBridgeEnabled()) {
    await startGuiTestBridge(appState);
  }
}
