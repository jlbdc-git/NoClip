import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'engine_transport.dart';

/// Thrown when the Python interpreter or the engine script cannot be located.
class EngineLaunchException implements Exception {
  EngineLaunchException(this.message);

  final String message;

  @override
  String toString() => message;
}

/// Locates the Python interpreter and the engine script and builds the
/// launch specification used to spawn the engine subprocess.
///
/// Resolution order: a packaged executable is locked to its adjacent engine
/// and bundled runtime. Development runs may use environment/settings overrides,
/// then the project venv or Python resolved from PATH.
///
/// The bundled runtime comes before PATH on purpose: a development run and the
/// packaged app must resolve the SAME interpreter, or transcription can work in
/// one and report "faster-whisper is not available" in the other.
class EngineLaunchResolver {
  EngineLaunchResolver({
    this.environment,
    this.currentDirectory,
    this.executableDirectoryForTesting,
    this.probeTimeout = const Duration(seconds: 6),
  });

  /// Injectable for tests; defaults to Platform.environment.
  final Map<String, String>? environment;
  final Directory? currentDirectory;
  final Directory? executableDirectoryForTesting;
  final Duration probeTimeout;

  Map<String, String> get _env => environment ?? Platform.environment;

  /// Returns the launch spec, or throws [EngineLaunchException] with a
  /// user-actionable message.
  Future<EngineLaunchSpec> resolve({String? settingsPath}) async {
    final script = findEngineScript();
    if (script == null) {
      throw EngineLaunchException(
        'engine/engine.py not found. Run from the project directory or set AI_CLIPPER_ENGINE.',
      );
    }
    // The engine script lives at <root>/engine/engine.py (or
    // <root>/LATEST_APPLICATION/engine/engine.py). The workspace settings live
    // at the NoClip root - the folder that owns pubspec.yaml and engine/ - so
    // the packaged app reads the same file the engine writes.
    final engineRoot = File(script).parent.parent.path;
    final packagedRoot = _packagedRoot(engineRoot);
    final workspaceRoot =
        packagedRoot ?? findWorkspaceRoot(script) ?? engineRoot;
    final resolvedSettings =
        settingsPath ?? _joinPath([workspaceRoot, 'settings', 'settings.json']);
    final python = await _resolvePython(
      settingsPath: resolvedSettings,
      workspaceRoot: workspaceRoot,
      packagedRoot: packagedRoot != null,
    );
    if (python == null) {
      throw EngineLaunchException(
        packagedRoot != null
            ? 'The packaged Python runtime could not start at '
                  '${_joinPath([packagedRoot, 'runtime', 'python', 'python.exe'])}. '
                  'The release package may be incomplete.'
            : 'Python runtime not found. Expected the development interpreter at '
                  'runtime\\venv\\Scripts\\python.exe, or Python 3.10+ on PATH.',
      );
    }
    final environment = packagedRoot == null
        ? Map<String, String>.of(_env)
        : <String, String>{};
    environment
      ..remove('AI_CLIPPER_ENGINE')
      ..remove('AI_CLIPPER_PYTHON')
      ..remove('PYTHONHOME')
      ..remove('PYTHONPATH')
      ..remove('PYTHONUSERBASE')
      ..remove('PYTHONSTARTUP')
      ..remove('VIRTUAL_ENV')
      ..addAll({'PYTHONIOENCODING': 'utf-8', 'PYTHONUNBUFFERED': '1'});
    if (packagedRoot != null) {
      final systemRoot = _env['SystemRoot'] ?? _env['WINDIR'] ?? r'C:\Windows';
      final pythonHome = _joinPath([packagedRoot, 'runtime', 'python']);
      final ffmpegBin = _joinPath([packagedRoot, 'runtime', 'bin']);
      // Preserve the OS loader path for SAPI/COM and Windows DLLs, but do not
      // inherit a developer PATH that could shadow the packaged tools.
      environment.addAll({
        'PATH': [
          pythonHome,
          _joinPath([pythonHome, 'DLLs']),
          _joinPath([pythonHome, 'Lib', 'site-packages', 'pywin32_system32']),
          ffmpegBin,
          _joinPath([systemRoot, 'System32']),
          systemRoot,
        ].join(';'),
        'SystemRoot': systemRoot,
        'WINDIR': systemRoot,
        'PATHEXT': '.COM;.EXE;.BAT;.CMD',
        'NOCLIP_ROOT': packagedRoot,
        'NOCLIP_DATA_ROOT': _joinPath([packagedRoot, 'workspace']),
      });
    }
    return EngineLaunchSpec(
      executable: python.executable,
      arguments: ['-u', script],
      workingDirectory: File(script).parent.parent.path,
      environment: environment,
    );
  }

  /// Walks up from the executable directory (then the current directory)
  /// looking for engine/engine.py. Returns null when not found.
  String? findEngineScript() {
    // A release package is identified by VERSION.txt, which every packaged build
    // carries. A `flutter build`/`flutter test` executable is ALSO called
    // NoClip.exe but lives under build\windows\... with no VERSION.txt, so
    // keying on the name alone made dev builds refuse to walk up and report
    // "engine/engine.py not found" while the engine was one folder above.
    // Release packages still never fall back to an engine in a parent folder.
    final packageMarker = File(_joinPath([_executableDirectory, 'VERSION.txt']));
    if (packageMarker.existsSync()) {
      final packagedScript = File(
        _joinPath([_executableDirectory, 'engine', 'engine.py']),
      );
      return packagedScript.existsSync() ? packagedScript.absolute.path : null;
    }
    final packagedRoot = _packagedRoot(_executableDirectory);
    if (packagedRoot != null) {
      final packagedScript = File(
        _joinPath([packagedRoot, 'engine', 'engine.py']),
      );
      return packagedScript.existsSync() ? packagedScript.absolute.path : null;
    }
    final envOverride = _env['AI_CLIPPER_ENGINE'];
    if (envOverride != null &&
        envOverride.isNotEmpty &&
        File(envOverride).existsSync()) {
      return File(envOverride).absolute.path;
    }

    final starts = <Directory>[
      ?currentDirectory,
      Directory(_executableDirectory),
      Directory.current,
    ];
    for (final start in starts) {
      var dir = start;
      for (var depth = 0; depth < 10; depth++) {
        final candidate = File(_joinPath([dir.path, 'engine', 'engine.py']));
        if (candidate.existsSync()) {
          return candidate.absolute.path;
        }
        final parent = dir.parent;
        if (parent.path == dir.path) break; // drive root
        dir = parent;
      }
    }
    return null;
  }

  String get _executableDirectory =>
      executableDirectoryForTesting?.path ??
      File(Platform.resolvedExecutable).parent.path;

  /// Walks up from the engine script looking for the NoClip root - the folder
  /// that owns both `pubspec.yaml` and `engine/`. Returns null when not found.
  ///
  /// This is the Dart twin of `core.paths.app_root()`, so the app and the
  /// engine always agree on where the workspace, models and runtime live.
  String? findWorkspaceRoot(String script) {
    var dir = File(script).parent.parent;
    for (var depth = 0; depth < 6; depth++) {
      final hasPubspec = File(_joinPath([dir.path, 'pubspec.yaml']))
          .existsSync();
      final hasEngine = Directory(_joinPath([dir.path, 'engine'])).existsSync();
      if (hasPubspec && hasEngine) return dir.path;
      final parent = dir.parent;
      if (parent.path == dir.path) break;
      dir = parent;
    }
    return null;
  }

  /// The interpreter NoClip ships with, when present. Release packages use a
  /// relocatable runtime at runtime/python; source checkouts retain the dev venv.
  String? bundledPython(String workspaceRoot) {
    final packaged = _joinPath([
      workspaceRoot,
      'runtime',
      'python',
      'python.exe',
    ]);
    if (File(packaged).existsSync()) return packaged;
    final development = _joinPath([
      workspaceRoot,
      'runtime',
      'venv',
      'Scripts',
      'python.exe',
    ]);
    return File(development).existsSync() ? development : null;
  }

  String? _packagedRoot(String workspaceRoot) {
    final marker = File(_joinPath([workspaceRoot, 'NoClip.exe']));
    final engine = File(_joinPath([workspaceRoot, 'engine', 'engine.py']));
    return marker.existsSync() && engine.existsSync() ? workspaceRoot : null;
  }

  Future<_PythonCandidate?> _resolvePython({
    String? settingsPath,
    String? workspaceRoot,
    bool packagedRoot = false,
  }) async {
    if (packagedRoot && workspaceRoot != null) {
      // A release package must never silently escape to a developer runtime,
      // settings override, or a Python installation found on PATH.
      final bundled = bundledPython(workspaceRoot);
      if (bundled == null) return null;
      final candidate = _PythonCandidate.executable(bundled);
      return await _works(candidate) ? candidate : null;
    }

    final envOverride = _env['AI_CLIPPER_PYTHON'];
    if (envOverride != null && envOverride.isNotEmpty) {
      final candidate = _PythonCandidate.executable(envOverride);
      if (await _works(candidate)) return candidate;
    }

    if (workspaceRoot != null) {
      final bundled = bundledPython(workspaceRoot);
      if (bundled != null) {
        final candidate = _PythonCandidate.executable(bundled);
        if (await _works(candidate)) return candidate;
      }
    }

    final settingsOverride = await _pythonPathFromSettings(settingsPath);
    if (settingsOverride != null && await _works(settingsOverride)) {
      return settingsOverride;
    }

    final candidates = <_PythonCandidate>[
      _PythonCandidate.command(['python']),
      _PythonCandidate.command(['py', '-3']),
      _PythonCandidate.command(['python3']),
    ];
    for (final candidate in candidates) {
      if (await _works(candidate)) return candidate;
    }
    return null;
  }

  /// Reads `python_path` from the engine settings file (if it exists) so the
  /// app can honour a configured interpreter without the engine running yet.
  Future<_PythonCandidate?> _pythonPathFromSettings(
    String? settingsPath,
  ) async {
    final path = settingsPath ?? '';
    if (path.isEmpty) return null;
    try {
      final file = File(path);
      if (!file.existsSync()) return null;
      final dynamic decoded = jsonDecode(await file.readAsString());
      if (decoded is! Map) return null;
      final raw = decoded['python_path'];
      if (raw is! String || raw.trim().isEmpty) return null;
      final configured = raw.trim();
      if (Directory(configured).existsSync()) {
        return _PythonCandidate.executable(
          _joinPath([configured, 'python.exe']),
        );
      }
      return _PythonCandidate.executable(configured);
    } catch (_) {
      return null; // corrupt settings must never block launch
    }
  }

  Future<bool> _works(_PythonCandidate candidate) async {
    try {
      final result = await Process.run(
        candidate.executable,
        [...candidate.prefixArgs, '--version'],
        stdoutEncoding: utf8,
        stderrEncoding: utf8,
      ).timeout(probeTimeout);
      final output = '${result.stdout} ${result.stderr}';
      return result.exitCode == 0 && output.contains('Python');
    } on ProcessException {
      return false;
    } on TimeoutException {
      return false;
    }
  }
}

class _PythonCandidate {
  _PythonCandidate.command(List<String> command)
    : executable = command.first,
      prefixArgs = command.sublist(1);

  const _PythonCandidate.executable(this.executable) : prefixArgs = const [];

  final String executable;
  final List<String> prefixArgs;
}

String _joinPath(List<String> parts) {
  var path = parts.first;
  for (final part in parts.skip(1)) {
    path = path.endsWith(Platform.pathSeparator)
        ? '$path$part'
        : '$path${Platform.pathSeparator}$part';
  }
  return path;
}
