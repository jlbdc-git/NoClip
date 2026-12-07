import 'dart:io';

import 'package:desktop_drop/desktop_drop.dart';
import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../engine/protocol.dart';
import '../../models/models.dart';
import '../../state/app_state.dart';
import '../widgets/common.dart';

/// A small parsed view of the engine's `media.probe` response (flat ffprobe
/// JSON: duration_s, video{width,height,fps}, audio{...}). No fabrication —
/// anything the probe did not report stays "unknown".
class _Probe {
  _Probe.fromMap(Map<String, dynamic> json)
      : durationS = (json['duration_s'] as num?)?.toDouble(),
        hasAudio = json['audio'] is Map,
        video = json['video'] is Map
            ? Map<String, dynamic>.from(json['video'] as Map)
            : const {};

  final double? durationS;
  final bool hasAudio;
  final Map<String, dynamic> video;

  String get durationLabel {
    final seconds = durationS;
    if (seconds == null) return 'unknown';
    final h = seconds ~/ 3600;
    final m = (seconds % 3600) ~/ 60;
    final s = (seconds % 60).round();
    return h > 0 ? '$h:${m.toString().padLeft(2, '0')}:...' : '$m:${s.toString().padLeft(2, '0')}';
  }

  String get resolutionLabel {
    final width = video['width'] as num?;
    final height = video['height'] as num?;
    if (width == null || height == null) return 'unknown';
    return '${width}x$height';
  }

  String get fpsLabel {
    final fps = video['fps'] as num?;
    return fps == null ? '?' : fps.toStringAsFixed(0);
  }
}

/// AI AUTO CLIPPER — the primary workflow.
///
/// One video in, one button: the engine runs transcription → clip discovery
/// (AI scoring, dedup) → auto-selection of the best N → 9:16 render with
/// captions → QC → compliance, all through the existing engine pipeline
/// (`oneclick.start` → persistent batch queue). This page drives EXISTING
/// services; it implements no processing of its own.
///
/// Progress is honest: a percentage only while the engine reports one, an
/// indeterminate bar when a stage cannot be measured yet.
class AutoClipperPage extends StatefulWidget {
  const AutoClipperPage({super.key, required this.onReview});

  /// Navigate to the Video Review center.
  final VoidCallback onReview;

  @override
  State<AutoClipperPage> createState() => _AutoClipperPageState();
}

class _AutoClipperPageState extends State<AutoClipperPage> {
  final TextEditingController _nameController = TextEditingController();
  String? _pickedPath;
  _Probe? _probe;
  bool probing = false;
  bool dragging = false;

  /// The completed job whose result panel the user dismissed with
  /// "Start another video". Only temporary UI focus — the job, its project
  /// and its rendered clips stay intact in the queue and Video Review.
  String? _dismissedJobId;

  /// Throttle for the pipeline status reconciliation below.
  DateTime _lastStatusPoll = DateTime.fromMillisecondsSinceEpoch(0);
  int maxClips = 10;
  bool captions = true;
  String captionPreset = 'clean';
  // FRAMING STYLE: the user's explicit choice, sent to the engine and saved on
  // the project. Smart Auto is the default for anything untouched.
  String framingStyle = 'smart';
  String contentPreset = 'general';
  String scorer = 'heuristic';
  String audioMode = 'clean';

  /// Stages of the existing engine pipeline, in call order, with the message
  /// fragments the engine's own stage names produce. Used purely for the
  /// checklist; the engine remains the source of truth.
  static const _stageKeys = <String, String>{
    'transcribe': 'Transcription (local speech-to-text)',
    'discover': 'Finding potential clips (AI scoring + dedup)',
    'select': 'Choosing the best clips',
    'render': 'Editing & rendering (9:16, captions, QC)',
    'compliance': 'Compliance check',
  };

  static const _stageKeywords = <String, List<String>>{
    'transcribe': ['ranscri'],
    'discover': ['inding', 'iscover', 'coring'],
    'select': ['electing', 'Selection'],
    'render': ['ender', 'ncoding', 'QC', 'edit'],
    'compliance': ['ompliance'],
  };

  @override
  void initState() {
    super.initState();
    _nameController.text = '';
    // Defaults come from Settings, so a user who prefers Preserve Full Frame
    // does not have to re-pick it for every video.
    final settings = context.read<AppState>().settings;
    framingStyle = settings?.framingStyle ?? 'smart';
    contentPreset = settings?.contentPreset ?? 'general';
  }

  @override
  void dispose() {
    _nameController.dispose();
    super.dispose();
  }

  String _defaultName(String path) {
    final base = path.split(Platform.pathSeparator).last;
    final dot = base.lastIndexOf('.');
    return dot > 0 ? base.substring(0, dot) : base;
  }

  // ------------------------------------------------------------- pick a video
  Future<void> _probePath(String path) async {
    setState(() {
      probing = true;
      _probe = null;
    });
    final state = context.read<AppState>();
    _Probe? parsed;
    try {
      final body = await state.rpc('media.probe',
          params: {'path': path}, timeout: const Duration(seconds: 120));
      parsed = _Probe.fromMap(body);
    } on RpcError catch (e) {
      state.setError('Could not inspect that file: [${e.code}] ${e.message}');
    } finally {
      if (mounted) {
        setState(() {
          probing = false;
          _probe = parsed;
        });
      }
    }
  }

  Future<void> _setPath(String path) async {
    if (!mounted) return;
    setState(() {
      _pickedPath = path;
      _nameController.text = _defaultName(path);
    });
    await _probePath(path);
  }

  Future<void> _pick() async {
    try {
      final file = await FilePicker.pickFile(type: FileType.video);
      final path = file?.path;
      if (path == null) return;
      await _setPath(path);
    } catch (e) {
      if (mounted) {
        context.read<AppState>().setError('Video picker failed: $e');
      }
    }
  }

  Future<void> _onDropped(DropDoneDetails details) async {
    for (final f in details.files) {
      if (f.path.isNotEmpty) {
        await _setPath(f.path);
        return;
      }
    }
  }

  // ------------------------------------------------------------------ start
  Future<void> _start() async {
    final path = _pickedPath;
    if (path == null) return;
    _dismissedJobId = null;
    final state = context.read<AppState>();
    final name = _nameController.text.trim().isEmpty
        ? _defaultName(path)
        : _nameController.text.trim();
    final error = await state.startOneClick(
      name: name,
      sourcePath: path,
      maxClips: maxClips,
      options: {
        'captions': captions,
        'caption_preset': captionPreset,
        'framing_style': framingStyle,
        'content_preset': contentPreset,
        'scorer': scorer,
        'audio_mode': audioMode,
      },
    );
    if (error != null) return; // error already surfaced via setError
    state.setNotice(
        'AI processing queued. The engine keeps working even if you leave '
        'this page — check the Video Review center for finished clips.');
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final job = state.pipelineJob;
    final pipelineActive = job != null && job.isActive;
    // EVERY terminal state stays on screen, including failed/cancelled: a
    // pipeline that crashes must never silently snap back to the import view
    // as if the button had done nothing.
    final pipelineDone = job != null && job.isTerminal;
    final showPipeline = job != null &&
        job.id != _dismissedJobId &&
        (pipelineActive || pipelineDone);
    if (pipelineActive) _reconcilePipeline(state, job);

    return Scaffold(
      appBar: AppBar(title: const Text('AI Auto Clipper')),
      body: Center(
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 760),
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: showPipeline
                ? _pipelinePanel(context, state, job)
                : _setupPanel(context, state, job),
          ),
        ),
      ),
    );
  }

  /// While the pipeline runs, ask the engine for its real row every few
  /// seconds. `job.update` events normally drive this panel, but a missed push
  /// used to leave it frozen at the last percentage forever (the button looked
  /// dead). Post-frame scheduling keeps this out of build and timer-free.
  void _reconcilePipeline(AppState state, JobInfo job) {
    final now = DateTime.now();
    if (now.difference(_lastStatusPoll) < const Duration(seconds: 3)) return;
    _lastStatusPoll = now;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      state.refreshQueue();
    });
  }

  // --------------------------------------------------------------- setup view
  Widget _setupPanel(BuildContext context, AppState state, JobInfo? lastJob) {
    final scheme = Theme.of(context).colorScheme;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (lastJob != null && lastJob.status == 'failed')
          Padding(
            padding: const EdgeInsets.only(bottom: 12),
            child: Text(
              'Last run did not complete: ${lastJob.error ?? lastJob.status}. '
              'You can start again.',
              style: TextStyle(color: scheme.error),
            ),
          ),
        Text(
          'Give the AI a video — it handles the production work.',
          textAlign: TextAlign.center,
          style: Theme.of(context).textTheme.titleMedium,
        ),
        const SizedBox(height: 4),
        Text(
          'Transcribe → find clips → score → edit → render 9:16 → compliance.',
          textAlign: TextAlign.center,
          style: Theme.of(context)
              .textTheme
              .bodySmall
              ?.copyWith(color: scheme.onSurfaceVariant),
        ),
        const SizedBox(height: 20),
        // Drag & drop zone.
        DropTarget(
          onDragDone: _onDropped,
          onDragEntered: (_) => setState(() => dragging = true),
          onDragExited: (_) => setState(() => dragging = false),
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 150),
            padding: const EdgeInsets.symmetric(vertical: 32, horizontal: 16),
            decoration: BoxDecoration(
              borderRadius: BorderRadius.circular(14),
              border: Border.all(
                color: dragging ? scheme.primary : scheme.outlineVariant,
                width: dragging ? 2 : 1.5,
              ),
              color: dragging
                  ? scheme.primaryContainer.withValues(alpha: 0.35)
                  : scheme.surfaceContainerLowest,
            ),
            child: Column(
              children: [
                Icon(_pickedPath == null ? Icons.upload_file : Icons.video_file,
                    size: 44, color: scheme.primary),
                const SizedBox(height: 10),
                Text(
                  _pickedPath == null
                      ? 'Drop your video here'
                      : _pickedPath!.split(Platform.pathSeparator).last,
                  style: Theme.of(context).textTheme.titleMedium,
                  textAlign: TextAlign.center,
                ),
                if (_pickedPath != null) ...[
                  const SizedBox(height: 4),
                  Text(_pickedPath!,
                      style: Theme.of(context).textTheme.bodySmall,
                      overflow: TextOverflow.ellipsis),
                ],
                const SizedBox(height: 12),
                OutlinedButton.icon(
                  onPressed: probing ? null : _pick,
                  icon: const Icon(Icons.folder_open),
                  label: Text(_pickedPath == null
                      ? 'Select Video'
                      : 'Choose a different video'),
                ),
                const SizedBox(height: 8),
                if (probing)
                  const Column(
                    children: [
                      SizedBox(height: 4),
                      SizedBox(
                          width: 24, height: 24,
                          child: CircularProgressIndicator(strokeWidth: 2.5)),
                    ],
                  ),
                if (_pickedPath != null && !probing)
                  Text(
                    _probe == null
                        ? 'Media details unavailable — the engine needs FFmpeg'
                            ' installed and the file must be readable.'
                        : 'Duration: ${_probe!.durationLabel} · '
                            'Resolution: ${_probe!.resolutionLabel} · '
                            'FPS: ${_probe!.fpsLabel}'
                            '${_probe!.hasAudio ? '' : ' · NO AUDIO (transcription will fail)'}',
                    style: Theme.of(context).textTheme.bodySmall,
                    textAlign: TextAlign.center,
                  ),
              ],
            ),
          ),
        ),
        const SizedBox(height: 20),
        TextField(
          controller: _nameController,
          decoration: const InputDecoration(
            labelText: 'Project name',
            border: OutlineInputBorder(),
            isDense: true,
          ),
        ),
        const SizedBox(height: 16),
        _profileSection(context),
        const SizedBox(height: 24),
        FilledButton.icon(
          style: FilledButton.styleFrom(
            minimumSize: const Size.fromHeight(56),
            textStyle:
                const TextStyle(fontSize: 18, fontWeight: FontWeight.w600),
          ),
          onPressed: _pickedPath == null ? null : _start,
          icon: const Icon(Icons.auto_awesome),
          label: const Text('START AI PROCESSING'),
        ),
        if (_pickedPath == null)
          Padding(
            padding: const EdgeInsets.only(top: 10),
            child: Text('Select or drop a video to enable this button.',
                textAlign: TextAlign.center,
                style: Theme.of(context).textTheme.bodySmall),
          ),
      ],
    );
  }

  Widget _profileSection(BuildContext context) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text('Processing profile',
            style: Theme.of(context).textTheme.titleSmall),
        const SizedBox(height: 10),
        Wrap(
          spacing: 16,
          runSpacing: 10,
          children: [
            _dropdown(
              label: 'Clips to produce',
              value: maxClips == 50 ? 50 : maxClips,
              values: const {5: 'Top 5', 10: 'Top 10', 20: 'Top 20', 50: 'All usable'},
              display: (v) =>
                  v == 50 ? 'All usable (up to 50)' : 'Top $v',
              onChanged: (v) => setState(() => maxClips = v),
            ),
            _dropdown(
              label: 'Clip rating',
              value: scorer,
              values: const {
                'heuristic': 'AI heuristics',
                'llm': 'AI model (local)',
              },
              onChanged: (v) => setState(() {
                scorer = v;
                // Options requiring an LLM should be honest about what they
                // need: the engine reports llm info; nothing here pretends.
              }),
            ),
          ],
        ),
        const SizedBox(height: 10),
        Wrap(
          spacing: 16,
          runSpacing: 10,
          children: [
            _dropdown(
              label: 'FRAMING STYLE',
              value: framingStyle,
              values: framingStyleLabels,
              onChanged: (v) => setState(() => framingStyle = v),
            ),
            _dropdown(
              label: 'Content type',
              value: contentPreset,
              values: contentPresetLabels,
              onChanged: (v) => setState(() => contentPreset = v),
            ),
            _dropdown(
              label: 'Captions',
              value: captions ? captionPreset : '-',
              values: const {
                'clean': 'Enabled — Clean',
                'bold': 'Enabled — Bold',
                'subtitle': 'Enabled — Subtitles',
                'minimal': 'Enabled — Minimal',
                'podcast': 'Enabled — Podcast',
                'high_contrast': 'Enabled — High contrast',
                'karaoke': 'Enabled — Karaoke',
                'pop': 'Enabled — Pop',
                '-': 'Disabled',
              },
              onChanged: (v) => setState(() {
                if (v == '-') {
                  captions = false;
                } else {
                  captions = true;
                  captionPreset = v;
                }
              }),
            ),
            _dropdown(
              label: 'Audio',
              value: audioMode,
              values: const {
                'original': 'Original',
                'clean': 'Clean (normalised)',
                'enhanced': 'Enhanced (noise reduction)',
              },
              onChanged: (v) => setState(() => audioMode = v),
            ),
          ],
        ),
        const SizedBox(height: 10),
        Align(
          alignment: Alignment.centerLeft,
          child: Text(
            framingStyle == 'preserve'
                ? 'Preserve Full Frame keeps the ENTIRE original picture in '
                    'the 9:16 frame over a blurred backdrop - nothing is '
                    'cropped. Your choice is saved with this video.'
                : framingStyle == 'fullscreen'
                    ? 'Fullscreen Crop fills the 9:16 frame, but falls back to '
                        'the full picture when a crop would cut an important '
                        'face. Your choice is saved with this video.'
                    : 'Smart Auto follows the subject, and keeps the whole '
                        'picture when a crop would damage the composition. '
                        'Your choice is saved with this video.',
            style: Theme.of(context).textTheme.bodySmall,
          ),
        ),
      ],
    );
  }

  Widget _dropdown<T>({
    required String label,
    required T value,
    required Map<T, String> values,
    required ValueChanged<T> onChanged,
    String Function(T)? display,
  }) {
    final current = values.containsKey(value) ? value : values.keys.first;
    return ConstrainedBox(
      constraints: const BoxConstraints(minWidth: 240, maxWidth: 340),
      child: InputDecorator(
        decoration: InputDecoration(
          labelText: label,
          border: const OutlineInputBorder(),
          isDense: true,
        ),          child: DropdownButtonHideUnderline(
          child: DropdownButton<T>(
            isDense: true,
            isExpanded: true,
            value: current,
            items: [
              for (final entry in values.entries)
                DropdownMenuItem<T>(
                  value: entry.key,
                  child: Text(display?.call(entry.key) ?? entry.value,
                      overflow: TextOverflow.ellipsis),
                ),
            ],
            onChanged: (v) {
              if (v != null) onChanged(v);
            },
          ),
        ),
      ),
    );
  }

  /// Names the subsystem that failed, so a missing model, a bad source and a
  /// broken render never look like the same generic "processing failed".
  String _failureTitle(JobInfo job) {
    switch (job.errorCode ?? '') {
      case 'STT_UNAVAILABLE':
        return 'SPEECH-TO-TEXT UNAVAILABLE';
      case 'MODEL_DOWNLOAD_FAILED':
      case 'MODEL_CHECKSUM_MISMATCH':
        return 'WHISPER MODEL UNAVAILABLE';
      case 'TRANSCRIPTION_FAILED':
        return 'TRANSCRIPTION FAILED';
      case 'VISION_UNAVAILABLE':
        return 'FACE TRACKING UNAVAILABLE';
      case 'NO_CANDIDATES':
        return 'NO USABLE CLIPS FOUND';
      case 'RENDER_FAILED':
      case 'EXTERNAL_TOOL':
        return 'RENDERING FAILED';
      case 'INVALID_SOURCE':
        return 'SOURCE VIDEO REJECTED';
      case 'INTERNAL_ERROR':
        return 'ENGINE ERROR';
    }
    final detail = '${job.error ?? ''} ${job.message}'.toLowerCase();
    if (detail.contains('faster-whisper') || detail.contains('stt_unavailable')) {
      return 'SPEECH-TO-TEXT UNAVAILABLE';
    }
    if (detail.contains('transcrib')) return 'TRANSCRIPTION FAILED';
    if (detail.contains('ffmpeg') || detail.contains('render')) {
      return 'RENDERING FAILED';
    }
    return 'AI PROCESSING FAILED';
  }

  /// Loading state is not a failure. Only the model-loading phase gets its own
  /// headline; every other active stage keeps the familiar heading while the
  /// stage checklist and message name what is happening right now.
  String _activeTitle(JobInfo job) {
    final message = job.message.toLowerCase();
    final loadingModel = message.contains('whisper') ||
        message.contains('preparing model') ||
        message.contains('downloading model');
    return loadingModel ? 'SPEECH-TO-TEXT LOADING' : 'AI PROCESSING';
  }

  // --------------------------------------------------------------- pipeline
  Widget _pipelinePanel(BuildContext context, AppState state, JobInfo job) {
    final scheme = Theme.of(context).colorScheme;
    final done = job.status == 'completed';
    final failed = job.status == 'failed';
    final cancelled = job.status == 'cancelled';
    final message = job.message;
    final result = job.result;
    final title = done
        ? 'AI PROCESSING COMPLETE'
        : failed
            ? _failureTitle(job)
            : cancelled
                ? 'AI PROCESSING CANCELLED'
                : _activeTitle(job);

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            Icon(done
                    ? Icons.check_circle
                    : failed
                        ? Icons.error_outline
                        : cancelled
                            ? Icons.cancel_outlined
                            : Icons.autorenew,
                color: failed || cancelled ? scheme.error : scheme.primary,
                size: 28),
            const SizedBox(width: 10),
            Expanded(
              child: Text(title,
                  style: Theme.of(context).textTheme.titleLarge),
            ),
            if (job.isActive)
              TextButton(
                onPressed: () => state.cancelJob(job.id),
                child: const Text('Cancel'),
              ),
            // Engine events drive the panel; this asks the engine again if a
            // push was missed, so progress can never look frozen forever.
            TextButton(
              onPressed: () => state.refreshQueue(),
              child: const Text('Refresh'),
            ),
          ],
        ),
        const SizedBox(height: 6),
        Text(message.isEmpty ? 'Waiting for the engine…' : message),
        const SizedBox(height: 18),
        if (job.isActive)
          Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              // Honest progress: known percent only when engine reports it,
              // indeterminate otherwise.
              LinearProgressIndicator(
                value: job.progressPct > 0 ? job.progressPct / 100.0 : null,
                minHeight: 8,
              ),
              if (job.progressPct > 0)
                Padding(
                  padding: const EdgeInsets.only(top: 6),
                  child: Text(
                    'Progress: ${job.progressPct.toStringAsFixed(0)}%'
                    '${job.speedLabel != null ? ' · ${job.speedLabel}' : ''}',
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
                ),
            ],
          ),
        const SizedBox(height: 22),
        for (final entry in _stageKeys.entries)
          _stageRow(
            context,
            entry.value,
            _stageState(entry.key, message, done),
          ),
        const SizedBox(height: 12),
        if (done)
          _resultSummary(context, result)
        else if (failed || cancelled)
          Container(
            padding: const EdgeInsets.all(12),
            decoration: BoxDecoration(
              color: scheme.errorContainer.withValues(alpha: 0.4),
              borderRadius: BorderRadius.circular(8),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  failed
                      ? 'This run stopped at the stage named above.'
                      : 'This run was cancelled before it finished.',
                  style: Theme.of(context).textTheme.bodyMedium,
                ),
                if (job.error != null && job.error!.trim().isNotEmpty) ...[
                  const SizedBox(height: 6),
                  SelectableText(job.error!,
                      style: Theme.of(context).textTheme.bodySmall),
                ],
                const SizedBox(height: 10),
                Row(
                  children: [
                    FilledButton.icon(
                      onPressed: () async {
                        final ok = await state.retryQueueJob(job.id);
                        if (!ok) return;
                        await state.refreshQueue();
                      },
                      icon: const Icon(Icons.refresh),
                      label: const Text('Retry'),
                    ),
                    const SizedBox(width: 10),
                    TextButton(
                      onPressed: () => setState(() {
                        _dismissedJobId = job.id;
                        _pickedPath = null;
                        _probe = null;
                        _nameController.clear();
                      }),
                      child: const Text('Start another video'),
                    ),
                  ],
                ),
              ],
            ),
          )
        else
          Text(
            'The engine keeps working even if you leave this page. '
            'Finished clips appear in the Video Review center.',
            style: Theme.of(context).textTheme.bodySmall,
          ),
        const SizedBox(height: 24),
        FilledButton.icon(
          onPressed: widget.onReview,
          icon: const Icon(Icons.movie_filter),
          label: const Text('Open Video Review'),
        ),
        const SizedBox(height: 8),
        if (done)
          TextButton(
            onPressed: () => setState(() {
              // Back to the import/setup view so a different video can be
              // picked and started. Clears ONLY the local pick/probe state
              // and this panel's focus: the finished job, its project and
              // every rendered clip stay intact (queue history + Video
              // Review). Starting the next video replaces pipelineJobId,
              // which drives this panel again for the new job.
              _dismissedJobId = job.id;
              _pickedPath = null;
              _probe = null;
              _nameController.clear();
            }),
            child: const Text('Start another video'),
          ),
      ],
    );
  }

  /// done / active / pending for the stage checklist. Derived from the engine
  /// status message so it reflects real activity, never the other way round.
  String _stageState(String stage, String message, bool done) {
    if (done) return 'done';
    final hints = _stageKeywords[stage] ?? const <String>[];
    if (hints.any(message.contains)) return 'active';
    return 'pending';
  }

  Widget _stageRow(BuildContext context, String label, String stage) {
    final scheme = Theme.of(context).colorScheme;
    final icon = switch (stage) {
      'done' => Icon(Icons.check_circle, color: scheme.primary, size: 20),
      'active' => const SizedBox(
          width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2)),
      _ => Icon(Icons.radio_button_unchecked,
          color: scheme.outlineVariant, size: 20),
    };
    final color = stage == 'pending' ? scheme.onSurfaceVariant : scheme.onSurface;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        children: [
          icon,
          const SizedBox(width: 10),
          Expanded(
            child: Text(label,
                style: Theme.of(context)
                    .textTheme
                    .bodyMedium
                    ?.copyWith(color: color)),
          ),
        ],
      ),
    );
  }

  Widget _resultSummary(BuildContext context, Map<String, dynamic> result) {
    final rendered = (result['rendered'] as List?) ?? const [];
    final failedRows = (result['failed'] as List?) ?? const [];
    return InfoCard(
      title: 'Result',
      icon: Icons.check_circle,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'Clips found: ${result['clips_found'] ?? '—'} · '
            'Rendered: ${rendered.length} · '
            'Failed: ${failedRows.length}\n'
            'Compliance: ${result['compliance_verdict'] ?? '—'}'
            '${result['publish_ready'] == true ? ' (publish-ready)' : ''}',
            style: Theme.of(context).textTheme.bodyMedium,
          ),
          const SizedBox(height: 10),
          for (final row in rendered)
            Builder(builder: (context) {
              // A rendered clip is not a passing clip: show QC-failed renders
              // as warnings instead of a green check.
              final passed = row['qc_passed'] == true;
              return Padding(
                padding: const EdgeInsets.only(top: 4),
                child: Row(
                  children: [
                    Icon(passed ? Icons.check : Icons.warning_amber_rounded,
                        size: 16,
                        color: passed
                            ? Colors.green
                            : Theme.of(context).colorScheme.error),
                    const SizedBox(width: 6),
                    Expanded(
                      child: Text(
                        'Clip ${row['clip_id']} — ${row['status']}'
                        '${row['qc_summary'] != null ? ' · ${row['qc_summary']}' : ''}',
                        overflow: TextOverflow.ellipsis,
                      ),
                    ),
                  ],
                ),
              );
            }),
          for (final row in failedRows)
            Padding(
              padding: const EdgeInsets.only(top: 4),
              child: Row(
                children: [
                  Icon(Icons.error_outline,
                      size: 16,
                      color: Theme.of(context).colorScheme.error),
                  const SizedBox(width: 6),
                  Expanded(
                    child: Text(
                      'Clip ${row['clip_id']} failed: ${row['error']}',
                      overflow: TextOverflow.ellipsis,
                    ),
                  ),
                ],
              ),
            ),
        ],
      ),
    );
  }
}
