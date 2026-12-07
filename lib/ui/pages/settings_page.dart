import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../models/models.dart';
import '../../state/app_state.dart';
import '../widgets/common.dart';

class SettingsPage extends StatefulWidget {
  const SettingsPage({super.key});

  @override
  State<SettingsPage> createState() => _SettingsPageState();
}

class _SettingsPageState extends State<SettingsPage> {
  late final TextEditingController _dataRoot;
  late final TextEditingController _pythonPath;
  late final TextEditingController _ffmpegPath;
  late final TextEditingController _ffprobePath;
  String _logLevel = 'INFO';
  String _theme = 'system';
  bool _allowGpu = true;
  bool _hydrated = false;
  String _framingStyle = 'smart';
  String _contentPreset = 'general';

  static const _logLevels = ['DEBUG', 'INFO', 'WARNING', 'ERROR'];
  static const _themes = ['system', 'light', 'dark'];

  // The shared vocabulary (models.dart) is the same list the engine
  // validates against. These are DEFAULTS for new videos; an existing project
  // keeps the framing saved on it.

  @override
  void initState() {
    super.initState();
    _dataRoot = TextEditingController();
    _pythonPath = TextEditingController();
    _ffmpegPath = TextEditingController();
    _ffprobePath = TextEditingController();
    // Hydrate from current settings (or defaults) once.
    WidgetsBinding.instance.addPostFrameCallback((_) => _hydrate());
  }

  void _hydrate() {
    final settings = context.read<AppState>().settings;
    _dataRoot.text = settings?.dataRoot ?? '';
    _pythonPath.text = settings?.pythonPath ?? '';
    _ffmpegPath.text = settings?.ffmpegPath ?? '';
    _ffprobePath.text = settings?.ffprobePath ?? '';
    setState(() {
      _logLevel = settings?.logLevel ?? 'INFO';
      _theme = settings?.theme ?? 'system';
      _allowGpu = settings?.allowGpu ?? true;
      _framingStyle = settings?.framingStyle ?? 'smart';
      _contentPreset = settings?.contentPreset ?? 'general';
      _hydrated = true;
    });
  }

  @override
  void dispose() {
    _dataRoot.dispose();
    _pythonPath.dispose();
    _ffmpegPath.dispose();
    _ffprobePath.dispose();
    super.dispose();
  }

  Future<void> _save() async {
    final state = context.read<AppState>();
    final updated = AppSettings(
      dataRoot: _dataRoot.text.trim(),
      logLevel: _logLevel,
      allowGpu: _allowGpu,
      pythonPath: _pythonPath.text.trim(),
      ffmpegPath: _ffmpegPath.text.trim(),
      ffprobePath: _ffprobePath.text.trim(),
      theme: _theme,
      framingStyle: _framingStyle,
      contentPreset: _contentPreset,
    );
    final ok = await state.saveSettings(updated);
    if (mounted && ok) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Settings saved to workspace settings.json')),
      );
    } else if (mounted && state.lastError != null) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(state.lastError!)),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    return Scaffold(
      appBar: AppBar(
        title: const Text('Settings'),
        actions: [
          Padding(
            padding: const EdgeInsets.only(right: 16),
            child: FilledButton.icon(
              onPressed: state.savingSettings ? null : _save,
              icon: state.savingSettings
                  ? const SizedBox(
                      width: 14,
                      height: 14,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    )
                  : const Icon(Icons.save_outlined),
              label: const Text('Save'),
            ),
          ),
        ],
      ),
      body: !_hydrated
          ? const Center(child: CircularProgressIndicator())
          : ListView(
              padding: const EdgeInsets.all(16),
              children: [
                InfoCard(
                  title: 'Workspace',
                  icon: Icons.folder_outlined,
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      TextFormField(
                        controller: _dataRoot,
                        decoration: const InputDecoration(
                          labelText: 'Data root (workspace folder)',
                          helperText:
                              'Projects, sources, output, cache and logs live here. The folder is created on demand; existing data is NOT moved automatically.',
                          border: OutlineInputBorder(),
                        ),
                      ),
                      const SizedBox(height: 8),
                      Row(
                        children: [
                          TextButton.icon(
                            onPressed: () => state.openFolder(''),
                            icon: const Icon(Icons.open_in_new, size: 16),
                            label: const Text('Open current workspace'),
                          ),
                        ],
                      ),
                    ],
                  ),
                ),
                InfoCard(
                  title: 'Processing preferences',
                  icon: Icons.tune,
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      SwitchListTile(
                        contentPadding: EdgeInsets.zero,
                        title: const Text('Allow GPU acceleration'),
                        subtitle: const Text(
                          'Use NVIDIA GPU for AI workloads when practical (Phase 2+). The engine always falls back to CPU.',
                        ),
                        value: _allowGpu,
                        onChanged: (value) => setState(() => _allowGpu = value),
                      ),
                      DropdownButtonFormField<String>(
                        initialValue: _logLevel,
                        decoration: const InputDecoration(
                          labelText: 'Engine log level',
                          border: OutlineInputBorder(),
                        ),
                        items: [
                          for (final level in _logLevels)
                            DropdownMenuItem(value: level, child: Text(level)),
                        ],
                        onChanged: (value) => setState(() => _logLevel = value ?? 'INFO'),
                      ),
                      const SizedBox(height: 12),
                      DropdownButtonFormField<String>(
                        initialValue: _theme,
                        decoration: const InputDecoration(
                          labelText: 'Theme',
                          border: OutlineInputBorder(),
                        ),
                        items: [
                          for (final theme in _themes)
                            DropdownMenuItem(value: theme, child: Text(theme)),
                        ],
                        onChanged: (value) => setState(() => _theme = value ?? 'system'),
                      ),
                      const SizedBox(height: 12),
                      DropdownButtonFormField<String>(
                        // Re-key on hydration so the saved value is shown, not
                        // the default the first build happened to use.
                        key: ValueKey('framing-$_framingStyle'),
                        initialValue: _framingStyle,
                        decoration: const InputDecoration(
                          labelText: 'FRAMING STYLE (default for new videos)',
                          border: OutlineInputBorder(),
                        ),
                        items: [
                          for (final entry in framingStyleLabels.entries)
                            DropdownMenuItem(
                                value: entry.key, child: Text(entry.value)),
                        ],
                        onChanged: (value) =>
                            setState(() => _framingStyle = value ?? 'smart'),
                      ),
                      const SizedBox(height: 4),
                      Text(
                        'Smart Auto follows the subject and keeps the whole '
                        'picture when a crop would damage it. Preserve Full '
                        'Frame never crops. Fullscreen Crop fills the frame but '
                        'falls back when a subject would be cut.',
                        style: Theme.of(context).textTheme.bodySmall,
                      ),
                      const SizedBox(height: 12),
                      DropdownButtonFormField<String>(
                        key: ValueKey('preset-$_contentPreset'),
                        initialValue: _contentPreset,
                        decoration: const InputDecoration(
                          labelText: 'Content type (default for new videos)',
                          border: OutlineInputBorder(),
                        ),
                        items: [
                          for (final entry in contentPresetLabels.entries)
                            DropdownMenuItem(
                                value: entry.key, child: Text(entry.value)),
                        ],
                        onChanged: (value) =>
                            setState(() => _contentPreset = value ?? 'general'),
                      ),
                    ],
                  ),
                ),
                InfoCard(
                  title: 'Tool locations (optional overrides)',
                  icon: Icons.build_outlined,
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      TextFormField(
                        controller: _pythonPath,
                        decoration: const InputDecoration(
                          labelText: 'Python interpreter (applies on next app launch)',
                          hintText: 'Leave empty to auto-detect on PATH',
                          border: OutlineInputBorder(),
                        ),
                      ),
                      const SizedBox(height: 12),
                      TextFormField(
                        controller: _ffmpegPath,
                        decoration: const InputDecoration(
                          labelText: 'ffmpeg path (optional)',
                          hintText: 'Auto-detected from PATH / scoop when empty',
                          border: OutlineInputBorder(),
                        ),
                      ),
                      const SizedBox(height: 12),
                      TextFormField(
                        controller: _ffprobePath,
                        decoration: const InputDecoration(
                          labelText: 'ffprobe path (optional)',
                          hintText: 'Auto-detected from PATH / scoop when empty',
                          border: OutlineInputBorder(),
                        ),
                      ),
                    ],
                  ),
                ),
                InfoCard(
                  title: 'About storage & privacy',
                  icon: Icons.shield_outlined,
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: const [
                      Text(
                        'NoClip processes media and transcripts on this machine. Network access is used only for model downloads, research searches you start, and YouTube publishing/analytics after you connect an account. Workspace data stays here unless you export or publish it.',
                        style: TextStyle(fontSize: 12),
                      ),
                      SizedBox(height: 6),
                      Text(
                        'Settings are stored in <bootstrap root>/settings/settings.json and survive restarts.',
                        style: TextStyle(fontSize: 12),
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 24),
              ],
            ),
    );
  }
}
