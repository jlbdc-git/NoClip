import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import 'engine/engine_gateway.dart';
import 'state/app_state.dart';
import 'testing/app_capture.dart';
import 'ui/shell.dart';
import 'ui/widgets/brand.dart';

class AiClipperApp extends StatefulWidget {
  const AiClipperApp({super.key, required this.appState});

  final AppState appState;

  @override
  State<AiClipperApp> createState() => _AiClipperAppState();
}

class _AiClipperAppState extends State<AiClipperApp> {
  bool _starting = true;

  @override
  void initState() {
    super.initState();
    // Start the engine shortly after first frame so the branded splash is
    // visible immediately even if the local engine takes a moment.
    WidgetsBinding.instance.addPostFrameCallback((_) async {
      try {
        await widget.appState.initialize();
      } finally {
        if (mounted) setState(() => _starting = false);
      }
    });
  }

  @override
  void dispose() {
    // Give the engine a moment to shut down cleanly when the app closes.
    final gateway = widget.appState.gateway;
    widget.appState.dispose();
    shutdownGateway(gateway);
    super.dispose();
  }

  static Future<void> shutdownGateway(EngineGateway gateway) async {
    try {
      await gateway.stop();
    } catch (e) {
      debugPrint('gateway stop during shutdown: $e');
    }
    try {
      gateway.dispose();
    } catch (e) {
      debugPrint('gateway dispose during shutdown: $e');
    }
  }

  @override
  Widget build(BuildContext context) {
    return RepaintBoundary(
      key: appCaptureBoundaryKey,
      child: ChangeNotifierProvider<AppState>.value(
        value: widget.appState,
        child: Consumer<AppState>(
          builder: (context, state, _) {
            return MaterialApp(
              title: 'NoClip',
              onGenerateTitle: (_) => 'NoClip',
              debugShowCheckedModeBanner: false,
              themeMode: _themeMode(state.settings?.theme),
              theme: ThemeData(
                useMaterial3: true,
                colorScheme: ColorScheme.fromSeed(
                  seedColor: const Color(0xFF2F7BFF),
                ),
              ),
              darkTheme: ThemeData(
                useMaterial3: true,
                colorScheme: ColorScheme.fromSeed(
                  seedColor: const Color(0xFF2F7BFF),
                  brightness: Brightness.dark,
                ).copyWith(surface: const Color(0xFF0B1220)),
                scaffoldBackgroundColor: const Color(0xFF0B1220),
              ),
              // A short cross-fade carries the splash into the shell; the
              // splash itself stays up only while the engine initialises.
              home: AnimatedSwitcher(
                duration: const Duration(milliseconds: 220),
                switchInCurve: Curves.easeOut,
                switchOutCurve: Curves.easeIn,
                child: _starting
                    ? const BrandSplash(key: ValueKey('brand-splash'))
                    : const ShellPage(key: ValueKey('app-shell')),
              ),
            );
          },
        ),
      ),
    );
  }

  ThemeMode _themeMode(String? setting) {
    switch (setting) {
      case 'light':
        return ThemeMode.light;
      case 'dark':
        return ThemeMode.dark;
      default:
        return ThemeMode.system;
    }
  }
}
