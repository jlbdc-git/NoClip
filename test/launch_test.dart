import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:ai_clipper/engine/launch.dart';

void main() {
  group('EngineLaunchResolver packaged runtime', () {
    late Directory temp;
    late Directory package;
    late Directory source;

    setUp(() {
      temp = Directory.systemTemp.createTempSync('noclip-launch-');
      package = Directory(
        '${temp.path}${Platform.pathSeparator}LATEST_APPLICATION',
      )..createSync(recursive: true);
      source = Directory('${temp.path}${Platform.pathSeparator}source')
        ..createSync(recursive: true);
      Directory('${source.path}${Platform.pathSeparator}engine')
          .createSync(recursive: true);
      File(
        '${source.path}${Platform.pathSeparator}engine${Platform.pathSeparator}engine.py',
      ).writeAsStringSync('pass');
      File('${source.path}${Platform.pathSeparator}pubspec.yaml')
          .writeAsStringSync('name: source');
      Directory('${package.path}${Platform.pathSeparator}engine')
          .createSync(recursive: true);
      File(
        '${package.path}${Platform.pathSeparator}engine${Platform.pathSeparator}engine.py',
      ).writeAsStringSync('pass');
      File('${package.path}${Platform.pathSeparator}NoClip.exe')
          .writeAsStringSync('package marker');
      // Packages carry VERSION.txt; a plain `flutter build` executable does not.
      File('${package.path}${Platform.pathSeparator}VERSION.txt')
          .writeAsStringSync('Application: NoClip');
      Directory(
        '${package.path}${Platform.pathSeparator}runtime${Platform.pathSeparator}python',
      ).createSync(recursive: true);
      File(
        '${package.path}${Platform.pathSeparator}runtime${Platform.pathSeparator}python${Platform.pathSeparator}python.exe',
      ).writeAsStringSync('not executable: path resolution only');
      Directory(
        '${package.path}${Platform.pathSeparator}runtime${Platform.pathSeparator}bin',
      ).createSync(recursive: true);
    });

    tearDown(() => temp.deleteSync(recursive: true));

    test('package runtime outranks configured and PATH Python', () {
      final resolver = EngineLaunchResolver(
        environment: {
          'AI_CLIPPER_PYTHON': 'python',
          'PATH': 'C:\\external-python',
          'SystemRoot': r'C:\Windows',
        },
        currentDirectory: package,
        executableDirectoryForTesting: package,
      );
      expect(
        resolver.findEngineScript(),
        '${package.path}${Platform.pathSeparator}engine${Platform.pathSeparator}engine.py',
      );
      expect(
        resolver.bundledPython(package.path),
        '${package.path}${Platform.pathSeparator}runtime${Platform.pathSeparator}python${Platform.pathSeparator}python.exe',
      );
      expect(resolver.findWorkspaceRoot(resolver.findEngineScript()!), isNull);
    });

    test('a build-tree executable is not mistaken for a release package', () {
      // Same exe name as a package, no VERSION.txt: `flutter test
      // integration_test/...` runs from build\\windows\\... and must still find
      // the engine in the source tree above it.
      File('${package.path}${Platform.pathSeparator}VERSION.txt').deleteSync();
      final resolver = EngineLaunchResolver(
        environment: const {},
        currentDirectory: source,
        executableDirectoryForTesting: package,
      );
      expect(
        resolver.findEngineScript(),
        '${package.path}${Platform.pathSeparator}engine${Platform.pathSeparator}engine.py',
      );
    });

    test('release package marker prevents parent/source engine fallback', () {
      File(
        '${package.path}${Platform.pathSeparator}engine${Platform.pathSeparator}engine.py',
      ).deleteSync();
      final resolver = EngineLaunchResolver(
        environment: {
          'AI_CLIPPER_ENGINE':
              '${source.path}${Platform.pathSeparator}engine${Platform.pathSeparator}engine.py',
        },
        currentDirectory: package,
        executableDirectoryForTesting: package,
      );
      expect(resolver.findEngineScript(), isNull);
    });

    test('source checkout still identifies its workspace and dev interpreter', () {
      final resolver = EngineLaunchResolver(
        environment: const {},
        currentDirectory: source,
      );
      final script =
          '${source.path}${Platform.pathSeparator}engine${Platform.pathSeparator}engine.py';
      expect(resolver.findWorkspaceRoot(script), source.path);
      expect(resolver.bundledPython(source.path), isNull);
    });
  });
}
