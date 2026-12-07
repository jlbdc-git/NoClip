import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../models/models.dart';
import '../../state/app_state.dart';
import '../widgets/common.dart';

class ProjectDetailPage extends StatefulWidget {
  const ProjectDetailPage({super.key, required this.projectId});

  final String projectId;

  @override
  State<ProjectDetailPage> createState() => _ProjectDetailPageState();
}

class _ProjectDetailPageState extends State<ProjectDetailPage> {
  final Set<String> _handledTerminalJobs = {};
  String _search = '';
  int? _selectedSegmentId;
  String _language = '';
  String _model = '';
  String _scorer = 'heuristic';
  bool _showFiltered = false;
  String? _expandedClipId;

  // Phase 4 render controls
  String _captionPreset = 'clean';
  // The project's saved framing choice (Smart Auto when never chosen).
  String _reframe = 'smart';
  String _contentPreset = 'general';

  static const _modelChoices = ['tiny', 'base', 'small', 'medium', 'large-v3'];

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) async {
      final state = context.read<AppState>();
      final project = await state.loadProject(widget.projectId);
      if (mounted && project != null) {
        setState(() {
          _reframe = project.framingStyle;
          _contentPreset = project.contentPreset;
        });
      }
      state.loadClips(widget.projectId);
      state.loadRenders(widget.projectId);
      state.loadAssets(widget.projectId);
      state.loadResearch(widget.projectId);
      state.loadPublications(widget.projectId);
      final model = state.sttInfo?.defaultModel ?? 'small';
      if (mounted) setState(() => _model = model);
    });
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final project = state.projectDetails[widget.projectId];
    final transcript = state.transcripts[widget.projectId];
    final job = state.activeJobForProject(widget.projectId, 'transcribe');

    // When a transcription, discovery or render job reaches a terminal state,
    // refresh the data that job produced.
    if (job != null && !job.isActive && _handledTerminalJobs.add('${job.type}:${job.id}')) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (!mounted) return;
        final state = context.read<AppState>();
        state.loadProject(widget.projectId);
        state.refreshProjects();
        if (job.type == 'discover') {
          state.loadClips(widget.projectId);
        }
        if (job.type == 'render') {
          state.loadRenders(widget.projectId);
          state.refreshVisionInfo();
        }
      });
    }
    final discoverJob = state.activeJobForProject(widget.projectId, 'discover');
    final renderJob = state.activeJobForProject(widget.projectId, 'render');

    final title = project?.name ?? 'Project';
    return DefaultTabController(
      length: 6,
      child: Scaffold(
        appBar: AppBar(
          title: Text(title, overflow: TextOverflow.ellipsis),
          actions: [
            IconButton(
              tooltip: 'Refresh',
              onPressed: () {
                state.loadProject(widget.projectId);
                state.loadClips(widget.projectId);
                state.loadRenders(widget.projectId);
                state.loadAssets(widget.projectId);
                state.loadResearch(widget.projectId);
                state.loadPublications(widget.projectId);
              },
              icon: const Icon(Icons.refresh),
            ),
            const SizedBox(width: 8),
          ],
          bottom: const TabBar(tabs: [
            Tab(text: 'Transcription'),
            Tab(text: 'Clip Finder'),
            Tab(text: 'Auto Edit'),
            Tab(text: 'Assets'),
            Tab(key: Key('projectTabResearch'), text: 'Research'),
            Tab(text: 'Publishing'),
          ]),
        ),
        body: project == null
            ? const Center(child: CircularProgressIndicator())
            : TabBarView(children: [
                _buildBody(context, state, project, transcript, job),
                _clipsTab(context, state, project, discoverJob),
                _autoEditTab(context, state, project, renderJob),
                _assetsTab(context, state, project),
                _researchTab(context, state, project),
                _publishingTab(context, state, project),
              ]),
      ),
    );
  }

  Widget _buildBody(BuildContext context, AppState state, ProjectSummary project,
      Transcript? transcript, JobInfo? job) {
    if (project.isCorrupt) {
      return EmptyState(
        icon: Icons.warning_amber,
        title: 'Project is unreadable',
        message: project.error ?? 'project.json is corrupt.',
      );
    }
    return Column(
      children: [
        Expanded(
          flex: 5,
          child: ListView(
            padding: const EdgeInsets.all(16),
            children: [
              _sourceCard(context, state, project),
              const SizedBox(height: 12),
              _transcriptionCard(context, state, project, transcript, job),
            ],
          ),
        ),
        const VerticalDivider(width: 1),
        Expanded(flex: 6, child: _transcriptArea(context, state, transcript)),
      ],
    );
  }

  // -------------------------------------------------------------- source card
  Widget _sourceCard(BuildContext context, AppState state, ProjectSummary project) {
    final source = project.sourceMedia;
    return InfoCard(
      title: 'Source Media',
      icon: Icons.video_file_outlined,
      actions: [
        if (source == null)
          FilledButton.icon(
            onPressed: state.importingMedia ? null : () => _pickAndImport(context, state),
            icon: state.importingMedia
                ? const SizedBox(
                    width: 14, height: 14,
                    child: CircularProgressIndicator(strokeWidth: 2))
                : const Icon(Icons.upload_file),
            label: const Text('Import video'),
          ),
      ],
      child: source == null
          ? const Text(
              'No media imported yet. The original file is never modified; '
              'a copy is stored in the workspace sources folder by default.',
              style: TextStyle(fontSize: 12),
            )
          : Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                KeyValueRow(keyLabel: 'File', value: source.filename, mono: true),
                if (source.durationS != null)
                  KeyValueRow(keyLabel: 'Duration', value: '${source.durationS!.toStringAsFixed(1)} s'),
                if (source.video?['width'] != null)
                  KeyValueRow(keyLabel: 'Video', value:
                      '${source.video!['width']}×${source.video!['height']} · '
                      '${source.video?['codec'] ?? "?"} · '
                      '${source.video?['fps'] ?? "?"} fps'),
                KeyValueRow(
                  keyLabel: 'Audio',
                  value: source.hasAudio
                      ? '${source.audio?['codec'] ?? "?"} · ${source.audio?['sample_rate'] ?? "?"} Hz'
                      : 'NO AUDIO STREAM (transcription impossible)',
                ),
                KeyValueRow(keyLabel: 'Size', value: formatBytes(source.sizeBytes)),
                KeyValueRow(
                  keyLabel: 'Storage',
                  value: source.copied ? 'copied into workspace (original untouched)' : 'linked to original path',
                ),
              ],
            ),
    );
  }

  Future<void> _pickAndImport(BuildContext context, AppState state) async {
    final file = await FilePicker.pickFile(type: FileType.video);
    final path = file?.path;
    if (path == null) return;
    await state.importMedia(widget.projectId, path);
  }

  // ------------------------------------------------------- transcription card
  Widget _transcriptionCard(BuildContext context, AppState state,
      ProjectSummary project, Transcript? transcript, JobInfo? job) {
    final stt = state.sttInfo;
    final source = project.sourceMedia;
    final canStart = project.hasSource && (source?.hasAudio ?? false) && job == null;

    return InfoCard(
      title: 'Transcription',
      icon: Icons.graphic_eq,
      actions: [
        if (job != null && job.isActive)
          TextButton.icon(
            onPressed: () => state.cancelJob(job.id),
            icon: const Icon(Icons.cancel_outlined, size: 16),
            label: const Text('Cancel'),
          ),
      ],
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (job != null && job.isActive) ...[
            LinearProgressIndicator(value: job.progressPct / 100),
            const SizedBox(height: 8),
            Text('${job.status} · ${job.progressPct.toStringAsFixed(0)}% · ${job.message}',
                style: Theme.of(context).textTheme.bodySmall),
            const SizedBox(height: 8),
          ] else if (transcript != null && transcript.isReady) ...[
            Row(
              children: [
                Icon(Icons.check_circle, size: 16, color: Colors.green.shade600),
                const SizedBox(width: 6),
                Text(
                  'Ready: ${transcript.segments.length} segments · '
                  '${transcript.language ?? "?"} · ${transcript.modelName ?? "?"} '
                  'on ${transcript.device ?? "?"}'
                  '${transcript.speedX != null ? " · ${transcript.speedX}× realtime" : ""}',
                  style: Theme.of(context).textTheme.bodySmall,
                ),
              ],
            ),
            const SizedBox(height: 8),
          ] else if (transcript?.status == 'cancelled') ...[
            Text('Previous run was cancelled. Start again to re-transcribe from the beginning.',
                style: Theme.of(context).textTheme.bodySmall),
            const SizedBox(height: 8),
          ],
          if (job == null) ...[
            Row(
              children: [
                Expanded(
                  child: DropdownButtonFormField<String>(
                    initialValue: _model.isEmpty ? 'small' : _model,
                    decoration: const InputDecoration(
                      labelText: 'Whisper model',
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                    items: [
                      for (final m in _modelChoices)
                        DropdownMenuItem(
                          value: m,
                          child: Text(m + (stt?.downloadedModels.any((d) => d.contains(m)) == true
                              ? ' (downloaded)' : '')),
                        ),
                    ],
                    onChanged: (v) => setState(() => _model = v ?? 'small'),
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: TextFormField(
                    initialValue: _language,
                    decoration: const InputDecoration(
                      labelText: 'Language',
                      hintText: 'auto',
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                    onChanged: (v) => _language = v.trim().toLowerCase(),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 8),
            Row(
              children: [
                FilledButton.icon(
                  onPressed: canStart
                      ? () => state.startTranscription(
                            widget.projectId, model: _model, language: _language)
                      : null,
                  icon: const Icon(Icons.play_arrow),
                  label: const Text('Start transcription'),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Text(
                    _engineNote(stt, canStart),
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
                ),
              ],
            ),
          ],
        ],
      ),
    );
  }

  String _engineNote(SttInfo? stt, bool canStart) {
    if (stt == null || !stt.importOk) {
      return 'faster-whisper not installed - run: python -m pip install -r engine/requirements.txt';
    }
    final note = 'Engine device: ${stt.selectedDevice} (${stt.selectedComputeType})';
    if (stt.selectedDevice == 'cpu' && stt.cudaDeviceCount > 0) {
      return '$note - CUDA runtime unusable, using CPU';
    }
    if (stt.downloadedModels.isEmpty) {
      return '$note - first run downloads the model from Hugging Face';
    }
    return note;
  }

  // ---------------------------------------------------------- transcript area
  Widget _transcriptArea(BuildContext context, AppState state, Transcript? transcript) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 12, 16, 4),
          child: Row(
            children: [
              Text('Transcript', style: Theme.of(context).textTheme.titleSmall),
              const SizedBox(width: 8),
              if (transcript != null)
                Text('${transcript.segments.length} segments',
                    style: Theme.of(context).textTheme.bodySmall),
              const Spacer(),
              SizedBox(
                width: 220,
                child: TextField(
                  decoration: const InputDecoration(
                    hintText: 'Search transcript…',
                    prefixIcon: Icon(Icons.search, size: 18),
                    isDense: true,
                    border: OutlineInputBorder(),
                  ),
                  onChanged: (v) => setState(() => _search = v.toLowerCase()),
                ),
              ),
            ],
          ),
        ),
        const Divider(height: 1),
        Expanded(
          child: transcript == null || transcript.segments.isEmpty
              ? EmptyState(
                  icon: Icons.subtitles_outlined,
                  title: transcript?.status == 'processing'
                      ? 'Transcribing…'
                      : 'No transcript yet',
                  message: transcript?.status == 'processing'
                      ? 'Progress is shown above. This list fills in as segments complete.'
                      : 'Import a video with an audio stream and start transcription. Segments are timestamped and searchable.',
                )
              : _segmentList(context, transcript),
        ),
      ],
    );
  }

  Widget _segmentList(BuildContext context, Transcript transcript) {
    final query = _search;
    final visible = query.isEmpty
        ? transcript.segments
        : transcript.segments
            .where((s) => s.text.toLowerCase().contains(query))
            .toList();
    if (visible.isEmpty) {
      return const Center(child: Text('No segments match the search.'));
    }
    return ListView.builder(
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
      itemCount: visible.length,
      itemBuilder: (context, index) {
        final segment = visible[index];
        final selected = _selectedSegmentId == segment.id;
        return Card(
          margin: const EdgeInsets.only(bottom: 6),
          child: InkWell(
            onTap: () => setState(() {
              _selectedSegmentId = selected ? null : segment.id;
            }),
            child: Padding(
              padding: const EdgeInsets.all(12),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Container(
                        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                        decoration: BoxDecoration(
                          color: Theme.of(context).colorScheme.surfaceContainerHighest,
                          borderRadius: BorderRadius.circular(6),
                        ),
                        child: Text(
                          segment.timeLabel,
                          style: Theme.of(context).textTheme.labelSmall?.copyWith(
                                fontFamily: 'monospace',
                              ),
                        ),
                      ),
                      const SizedBox(width: 8),
                      if (segment.speaker != null)
                        Text('Speaker ${segment.speaker}',
                            style: Theme.of(context).textTheme.labelSmall),
                    ],
                  ),
                  const SizedBox(height: 6),
                  SelectableText(segment.text),
                  if (selected && segment.words.isNotEmpty) ...[
                    const SizedBox(height: 8),
                    Wrap(
                      spacing: 4,
                      runSpacing: 4,
                      children: [
                        for (final word in segment.words)
                          Tooltip(
                            message:
                                '${word.start.toStringAsFixed(2)}s - ${word.end.toStringAsFixed(2)}s\n'
                                'confidence ${(word.probability * 100).toStringAsFixed(0)}%',
                            child: Container(
                              padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                              decoration: BoxDecoration(
                                color: _wordColor(context, word.probability),
                                borderRadius: BorderRadius.circular(4),
                              ),
                              child: Text(
                                word.word,
                                style: Theme.of(context).textTheme.labelSmall,
                              ),
                            ),
                          ),
                      ],
                    ),
                  ],
                ],
              ),
            ),
          ),
        );
      },
    );
  }

  Color _wordColor(BuildContext context, double probability) {
    final scheme = Theme.of(context).colorScheme;
    if (probability >= 0.9) return scheme.secondaryContainer;
    if (probability >= 0.7) return scheme.tertiaryContainer;
    return scheme.errorContainer;
  }

  // --------------------------------------------------------------- clips tab
  Widget _clipsTab(BuildContext context, AppState state, ProjectSummary project,
      JobInfo? job) {
    final document = state.clips[widget.projectId];
    return Column(
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 12, 16, 8),
          child: _discoveryControls(context, state, project, document, job),
        ),
        const Divider(height: 1),
        Expanded(
          child: job != null && job.isActive
              ? _discoveryProgress(context, job)
              : document == null
                  ? EmptyState(
                      icon: Icons.auto_awesome_outlined,
                      title: 'No clips discovered yet',
                      message: project.transcriptStatus == 'ready'
                          ? 'Run discovery to split the transcript at natural boundaries and rank the candidates.'
                          : 'Transcribe the source first - clip discovery works on the transcript.',
                    )
                  : _candidateList(context, document),
        ),
      ],
    );
  }

  Widget _discoveryControls(BuildContext context, AppState state,
      ProjectSummary project, ClipsDocument? document, JobInfo? job) {
    final canRun = project.transcriptStatus == 'ready' &&
        (job == null || !job.isActive) &&
        !state.jobs.values.any((j) => j.isActive);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        // Wrap, and give the dropdown a bounded width: an unbounded
        // DropdownButtonFormField inside a Row is a layout error.
        Wrap(
          spacing: 12,
          runSpacing: 8,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            SizedBox(
              width: 260,
              child: DropdownButtonFormField<String>(
                initialValue: _scorer,
                decoration: const InputDecoration(
                  labelText: 'Scorer',
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
                items: const [
                  DropdownMenuItem(
                      value: 'heuristic',
                      child: Text('Heuristic (fast, deterministic)',
                          overflow: TextOverflow.ellipsis)),
                  DropdownMenuItem(
                      value: 'llm', child: Text('Local AI (Qwen3, slower)')),
                ],
                isExpanded: true,
                onChanged: canRun
                    ? (v) => setState(() => _scorer = v ?? 'heuristic')
                    : null,
              ),
            ),
            FilledButton.icon(
              onPressed: canRun
                  ? () => state.discoverClips(widget.projectId, scorer: _scorer)
                  : null,
              icon: const Icon(Icons.auto_awesome),
              label: Text(document == null ? 'Find clips' : 'Re-run discovery'),
            ),
          ],
        ),
        if (document != null) ...[
          const SizedBox(height: 8),
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Expanded(
                child: Text(
                  '${document.keptCount} clips · ${document.filteredCount} overlapping filtered · '
                  '${document.scorer} scorer · ${document.elapsedS.toStringAsFixed(1)} s'
                  '${document.llmModelFile != null ? " · ${document.llmModelFile}" : ""}',
                  style: Theme.of(context).textTheme.bodySmall,
                ),
              ),
              const SizedBox(width: 8),
              InkWell(
                onTap: () => setState(() => _showFiltered = !_showFiltered),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Checkbox(
                      value: _showFiltered,
                      onChanged: (v) => setState(() => _showFiltered = v ?? false),
                      visualDensity: VisualDensity.compact,
                    ),
                    const Text('Show filtered', style: TextStyle(fontSize: 12)),
                  ],
                ),
              ),
            ],
          ),
          Text(
            document.disclaimer,
            style: Theme.of(context)
                .textTheme
                .bodySmall
                ?.copyWith(fontStyle: FontStyle.italic),
          ),
        ] else
          Text(
            'Scores are an internal ranking - not a virality guarantee.',
            style: Theme.of(context)
                .textTheme
                .bodySmall
                ?.copyWith(fontStyle: FontStyle.italic),
          ),
      ],
    );
  }

  Widget _discoveryProgress(BuildContext context, JobInfo job) {
    return Center(
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          SizedBox(
            width: 320,
            child: LinearProgressIndicator(value: job.progressPct / 100),
          ),
          const SizedBox(height: 12),
          Text('${job.progressPct.toStringAsFixed(0)}% · ${job.message}'),
          const SizedBox(height: 12),
          OutlinedButton.icon(
            onPressed: () => context.read<AppState>().cancelJob(job.id),
            icon: const Icon(Icons.cancel_outlined, size: 16),
            label: const Text('Cancel'),
          ),
        ],
      ),
    );
  }

  List<ClipCandidate> _visibleCandidates(ClipsDocument document) {
    final candidates =
        _showFiltered ? document.candidates : document.candidates.where((c) => c.kept).toList();
    final filtered = candidates.toList()
      ..sort((a, b) => b.score.compareTo(a.score));
    return filtered;
  }

  Widget _candidateList(BuildContext context, ClipsDocument document) {
    final candidates = _visibleCandidates(document);
    if (candidates.isEmpty) {
      return const Center(child: Text('No candidates to show.'));
    }
    return ListView.builder(
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
      itemCount: candidates.length,
      itemBuilder: (context, index) {
        final candidate = candidates[index];
        return _candidateCard(context, candidate);
      },
    );
  }

  Widget _candidateCard(BuildContext context, ClipCandidate candidate) {
    final scheme = Theme.of(context).colorScheme;
    final expanded = _expandedClipId == candidate.id;
    final scoreColor = candidate.score >= 70
        ? Colors.green.shade700
        : candidate.score >= 40
            ? Colors.orange.shade700
            : scheme.error;
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      color: candidate.kept ? null : scheme.surfaceContainerHighest.withValues(alpha: 0.5),
      child: InkWell(
        onTap: () => setState(() {
          _expandedClipId = expanded ? null : candidate.id;
        }),
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  Container(
                    width: 52,
                    padding: const EdgeInsets.symmetric(vertical: 6),
                    decoration: BoxDecoration(
                      color: scoreColor.withValues(alpha: 0.12),
                      borderRadius: BorderRadius.circular(8),
                    ),
                    child: Column(
                      children: [
                        Text(candidate.score.toStringAsFixed(0),
                            style: TextStyle(
                                fontWeight: FontWeight.bold,
                                fontSize: 18,
                                color: scoreColor)),
                        Text('/100',
                            style: Theme.of(context)
                                .textTheme
                                .labelSmall
                                ?.copyWith(color: scoreColor)),
                      ],
                    ),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(candidate.timeLabel,
                            style: const TextStyle(fontFamily: 'monospace')), 
                        Text(
                          candidate.reason,
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                          style: Theme.of(context).textTheme.bodySmall,
                        ),
                      ],
                    ),
                  ),
                  Column(
                    crossAxisAlignment: CrossAxisAlignment.end,
                    children: [
                      Checkbox(
                        visualDensity: VisualDensity.compact,
                        value: candidate.selected,
                        onChanged: (v) => context.read<AppState>().updateClipOverride(
                              widget.projectId,
                              candidate.id,
                              selected: v ?? false,
                            ),
                      ),
                      if (candidate.overridden)
                        const Icon(Icons.edit_note, size: 16),
                      // Per-CLIP override: this clip can differ from the
                      // project's style without touching the project.
                      PopupMenuButton<String>(
                        tooltip: 'Framing for this clip only',
                        initialValue: candidate.framingStyle ?? '',
                        padding: EdgeInsets.zero,
                        iconSize: 18,
                        icon: Icon(
                          candidate.framingStyle == null
                              ? Icons.crop_free
                              : Icons.crop_16_9,
                          size: 18,
                          color: candidate.framingStyle == null
                              ? null
                              : Theme.of(context).colorScheme.primary,
                        ),
                        onSelected: (value) => context
                            .read<AppState>()
                            .updateClipOverride(widget.projectId,
                                candidate.id, framingStyle: value),
                        itemBuilder: (_) => [
                          PopupMenuItem(
                            value: '',
                            child: Text('Use project default '
                                '(${framingStyleLabel(_reframe)})'),
                          ),
                          for (final entry in framingStyleLabels.entries)
                            PopupMenuItem(
                                value: entry.key, child: Text(entry.value)),
                        ],
                      ),
                      if (context.watch<AppState>()
                              .activeJobForProject(widget.projectId, 'render') ==
                          null)
                        IconButton(
                          tooltip: 'Render this clip to 1080x1920',
                          visualDensity: VisualDensity.compact,
                          icon: const Icon(Icons.movie_filter_outlined, size: 18),
                          onPressed: () => context.read<AppState>().startRender(
                                widget.projectId,
                                candidate.id,
                                captionPreset: _captionPreset,
                                reframe: candidate.framingStyle ?? _reframe,
                                contentPreset: _contentPreset,
                              ),
                        ),
                    ],
                  ),
                ],
              ),
              if (!candidate.kept || !candidate.qualityPassed)
                Padding(
                  padding: const EdgeInsets.only(top: 4),
                  child: Text(
                    candidate.droppedReason != null
                        ? 'Rejected by the editorial check: '
                            '${candidate.qualityIssues.isEmpty ? candidate.droppedReason : candidate.qualityIssues.join("; ")}'
                        : 'Filtered: overlaps ${candidate.droppedFor ?? "a higher-ranked clip"} beyond tolerance',
                    style: Theme.of(context)
                        .textTheme
                        .labelSmall
                        ?.copyWith(color: scheme.onSurfaceVariant),
                  ),
                ),
              if (candidate.editCuts > 0)
                Padding(
                  padding: const EdgeInsets.only(top: 2),
                  child: Text(
                    'Edit plan: ${candidate.editCuts} pause/filler cut(s), '
                    '${candidate.editRemovedS.toStringAsFixed(1)}s removed',
                    style: Theme.of(context).textTheme.labelSmall,
                  ),
                ),
              if (expanded) ...[
                const SizedBox(height: 8),
                Container(
                  width: double.infinity,
                  padding: const EdgeInsets.all(10),
                  decoration: BoxDecoration(
                    color: scheme.surfaceContainerHighest.withValues(alpha: 0.4),
                    borderRadius: BorderRadius.circular(8),
                  ),
                  child: SelectableText(
                    candidate.textPreview ?? '',
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
                ),
                const SizedBox(height: 8),
                Wrap(
                  spacing: 6,
                  runSpacing: 4,
                  children: [
                    for (final entry in candidate.components.entries)
                      _componentChip(context, entry.key, entry.value),
                    if (candidate.llmScore != null)
                      Tooltip(
                        message: candidate.llmReason ?? '',
                        child: Chip(
                          label: Text('AI: ${candidate.llmScore!.toStringAsFixed(0)}',
                              style: const TextStyle(fontSize: 11)),
                          visualDensity: VisualDensity.compact,
                          padding: EdgeInsets.zero,
                        ),
                      ),
                  ],
                ),
                const SizedBox(height: 8),
                Row(
                  children: [
                    SizedBox(
                      width: 90,
                      child: TextFormField(
                        initialValue: candidate.score.toStringAsFixed(0),
                        decoration: const InputDecoration(
                          labelText: 'Override score',
                          border: OutlineInputBorder(),
                          isDense: true,
                        ),
                        keyboardType: TextInputType.number,
                        onFieldSubmitted: (value) {
                          final parsed = double.tryParse(value);
                          if (parsed != null && parsed >= 0 && parsed <= 100) {
                            context.read<AppState>().updateClipOverride(
                                  widget.projectId,
                                  candidate.id,
                                  score: parsed,
                                );
                          }
                        },
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: TextFormField(
                        initialValue: candidate.note ?? '',
                        decoration: const InputDecoration(
                          labelText: 'Note',
                          border: OutlineInputBorder(),
                          isDense: true,
                        ),
                        onFieldSubmitted: (value) => context
                            .read<AppState>()
                            .updateClipOverride(widget.projectId, candidate.id,
                                note: value),
                      ),
                    ),
                  ],
                ),
              ],
            ],
          ),
        ),
      ),
    );
  }

// ------------------------------------------------------------- Phase 4 tab
  Widget _autoEditTab(BuildContext context, AppState state,
      ProjectSummary project, JobInfo? job) {
    final document = state.clips[widget.projectId];
    final outputs = state.renders[widget.projectId] ?? const <RenderRecord>[];
    final selected = document?.candidates
            .where((c) => c.kept || c.selected)
            .toList() ??
        const <ClipCandidate>[];

    return Column(
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 12, 16, 8),
          child: _renderControls(context, state, project, document, selected, job),
        ),
        const Divider(height: 1),
        Expanded(
          child: job != null && job.isActive
              ? _renderProgress(context, job)
              : outputs.isEmpty
                  ? EmptyState(
                      icon: Icons.movie_filter_outlined,
                      title: 'No rendered clips yet',
                      message: project.transcriptStatus != 'ready'
                          ? 'Transcribe the source and run clip discovery first.'
                          : document == null
                              ? 'Run clip discovery to get candidates you can render.'
                              : 'Switch to the Clip Finder tab and press Render on a clip.',
                    )
                  : _renderList(context, outputs),
        ),
      ],
    );
  }

  Widget _renderControls(
    BuildContext context,
    AppState state,
    ProjectSummary project,
    ClipsDocument? document,
    List<ClipCandidate> candidates,
    JobInfo? job,
  ) {
    final busy = job != null && job.isActive;
    final anyActive = state.jobs.values.any((j) => j.isActive);
    final canRender = document != null &&
        candidates.isNotEmpty &&
        project.transcriptStatus == 'ready' &&
        !busy &&
        !anyActive;

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        // Wrap rather than Row so the controls never overflow a narrow pane.
        Wrap(
          spacing: 12,
          runSpacing: 8,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            SizedBox(
              width: 150,
              child: DropdownButtonFormField<String>(
                initialValue: _captionPreset,
                decoration: const InputDecoration(
                  labelText: 'Captions',
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
                items: const [
                  DropdownMenuItem(value: 'clean', child: Text('Clean')),
                  DropdownMenuItem(value: 'bold', child: Text('Bold')),
                  DropdownMenuItem(
                      value: 'subtitle', child: Text('Subtitle')),
                  DropdownMenuItem(value: 'minimal', child: Text('Minimal')),
                  DropdownMenuItem(value: 'podcast', child: Text('Podcast')),
                  DropdownMenuItem(
                      value: 'high_contrast', child: Text('High contrast')),
                  DropdownMenuItem(value: 'karaoke', child: Text('Karaoke')),
                  DropdownMenuItem(value: 'pop', child: Text('Pop')),
                ],
                isExpanded: true,
                onChanged: busy
                    ? null
                    : (v) => setState(() => _captionPreset = v ?? 'clean'),
              ),
            ),
            SizedBox(
              width: 240,
              child: DropdownButtonFormField<String>(
                key: ValueKey('framing-$_reframe'),
                initialValue: _reframe,
                decoration: const InputDecoration(
                  labelText: 'FRAMING STYLE',
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
                items: [
                  for (final entry in framingStyleLabels.entries)
                    DropdownMenuItem(value: entry.key, child: Text(entry.value)),
                ],
                isExpanded: true,
                onChanged: busy
                    ? null
                    : (v) {
                        final style = v ?? 'smart';
                        setState(() => _reframe = style);
                        _saveFraming(style, _contentPreset);
                      },
              ),
            ),
            SizedBox(
              width: 230,
              child: DropdownButtonFormField<String>(
                key: ValueKey('preset-$_contentPreset'),
                initialValue: _contentPreset,
                decoration: const InputDecoration(
                  labelText: 'Content type',
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
                items: [
                  for (final entry in contentPresetLabels.entries)
                    DropdownMenuItem(value: entry.key, child: Text(entry.value)),
                ],
                isExpanded: true,
                onChanged: busy
                    ? null
                    : (v) {
                        final preset = v ?? 'general';
                        setState(() => _contentPreset = preset);
                        _saveFraming(_reframe, preset);
                      },
              ),
            ),
            if (candidates.isNotEmpty)
              FilledButton.icon(
                onPressed: canRender
                    ? () => _renderEach(context, state, candidates)
                    : null,
                icon: const Icon(Icons.movie_filter),
                label: Text('Render all (${candidates.length})'),
              ),
          ],
        ),
        const SizedBox(height: 8),
        _visionStatusLine(context, state.visionInfo),
        if (job != null && job.isActive) ...[
          const SizedBox(height: 8),
          LinearProgressIndicator(value: job.progressPct / 100),
          const SizedBox(height: 4),
          Text(
            '${job.status} · ${job.progressPct.toStringAsFixed(0)}% · ${job.message}',
            style: Theme.of(context).textTheme.bodySmall,
          ),
        ],
      ],
    );
  }

  Widget _visionStatusLine(BuildContext context, VisionInfo? vision) {
    final scheme = Theme.of(context).colorScheme;
    if (vision == null) {
      return Text('Checking face-detection model...',
          style: Theme.of(context).textTheme.bodySmall);
    }
    final bool ready = vision.ready;
    final bool missingImport = !vision.importOk;
    final IconData icon = ready
        ? Icons.face_retouching_natural
        : missingImport
            ? Icons.warning_amber
            : Icons.info_outline;
    final Color color = ready
        ? Colors.green.shade600
        : missingImport
            ? scheme.error
            : scheme.onSurfaceVariant;
    final String label = ready
        ? 'Face tracking ready: ${vision.modelFile} (${vision.licence}, sha256 verified)'
        : missingImport
            ? 'opencv is not installed, so reframing falls back to a centre crop. ${vision.installHint}'
            : 'Face tracker not downloaded yet (${vision.modelFile}, '
                '${vision.expectedSizeBytes} B, ${vision.licence}) - downloaded on the first render';
    return Row(
      children: [
        Icon(icon, size: 14, color: color),
        const SizedBox(width: 6),
        Expanded(
          child: Text(label, style: Theme.of(context).textTheme.bodySmall),
        ),
      ],
    );
  }

  /// Persist the framing choice on the project. Rendering later (or after a
  /// restart) reads it back from project.json.
  Future<void> _saveFraming(String style, String preset) async {
    final state = context.read<AppState>();
    final saved = await state.updateProjectFraming(
      widget.projectId,
      style: style,
      contentPreset: preset,
    );
    if (!saved && mounted && state.lastError != null) {
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(state.lastError!)));
    }
  }

  Future<void> _renderEach(BuildContext context, AppState state,
      List<ClipCandidate> candidates) async {
    final messenger = ScaffoldMessenger.of(context);
    // The engine runs one job per project, so renders are queued one by one.
    for (var index = 0; index < candidates.length; index++) {
      final candidate = candidates[index];
      final started = await state.startRender(
        widget.projectId,
        candidate.id,
        captionPreset: _captionPreset,
        // A per-clip override wins over the project's style.
        reframe: candidate.framingStyle ?? _reframe,
        contentPreset: _contentPreset,
      );
      if (!started || !mounted) return;
      final deadline = DateTime.now().add(const Duration(minutes: 15));
      while (mounted && DateTime.now().isBefore(deadline)) {
        await Future<void>.delayed(const Duration(milliseconds: 900));
        if (state.activeJobForProject(widget.projectId, 'render') == null) {
          break;
        }
      }
      await state.loadRenders(widget.projectId);
      messenger.showSnackBar(SnackBar(
        content: Text('Rendered ${index + 1}/${candidates.length}'),
        duration: const Duration(milliseconds: 900),
      ));
    }
  }

  Widget _renderProgress(BuildContext context, JobInfo job) {
    return Center(
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          SizedBox(
            width: 320,
            child: LinearProgressIndicator(value: job.progressPct / 100),
          ),
          const SizedBox(height: 12),
          Text('${job.progressPct.toStringAsFixed(0)}% · ${job.message}'),
          const SizedBox(height: 12),
          OutlinedButton.icon(
            onPressed: () => context.read<AppState>().cancelJob(job.id),
            icon: const Icon(Icons.cancel_outlined, size: 16),
            label: const Text('Cancel'),
          ),
        ],
      ),
    );
  }

  Widget _renderList(BuildContext context, List<RenderRecord> outputs) {
    final scheme = Theme.of(context).colorScheme;
    return ListView.builder(
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
      itemCount: outputs.length,
      itemBuilder: (context, index) {
        final output = outputs[index];
        final Color qcColor =
            output.qc.passed ? Colors.green.shade600 : scheme.error;
        return Card(
          margin: const EdgeInsets.only(bottom: 8),
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Container(
                  width: 40,
                  height: 64,
                  alignment: Alignment.center,
                  decoration: BoxDecoration(
                    color: scheme.surfaceContainerHighest,
                    borderRadius: BorderRadius.circular(6),
                  ),
                  child: const Icon(Icons.aspect_ratio, size: 18),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        '${output.id}  ·  clip ${output.clipId}',
                        style: const TextStyle(
                            fontFamily: 'monospace', fontSize: 12),
                      ),
                      const SizedBox(height: 4),
                      Row(
                        children: [
                          Icon(
                            output.qc.passed
                                ? Icons.check_circle
                                : Icons.error_outline,
                            size: 14,
                            color: qcColor,
                          ),
                          const SizedBox(width: 4),
                          Flexible(
                            child: Text(
                              output.qc.summary,
                              style: Theme.of(context)
                                  .textTheme
                                  .bodySmall
                                  ?.copyWith(color: qcColor),
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 4),
                      Text(
                        '${output.sizeLabel} · ${output.elapsedS.toStringAsFixed(1)} s encode · '
                        '${framingStyleLabel(output.framingStyle)} → '
                        '${reframeModeLabel(output.reframeMode)} · '
                        'captions ${output.captionPreset} '
                        '(${output.captionEvents} lines)',
                        style: Theme.of(context).textTheme.labelSmall,
                      ),
                      if (output.fallbackReason.isNotEmpty)
                        Text(
                          'Crop rejected by QC, re-rendered as the full picture: '
                          '${output.fallbackReason}',
                          style: Theme.of(context)
                              .textTheme
                              .labelSmall
                              ?.copyWith(color: scheme.error),
                        ),
                      SelectableText(
                        output.path,
                        style: Theme.of(context)
                            .textTheme
                            .labelSmall
                            ?.copyWith(fontFamily: 'monospace'),
                      ),
                      for (final issue in output.qc.issues)
                        Text(
                          '! ${issue['check']}: ${issue['detail']}',
                          style: Theme.of(context)
                              .textTheme
                              .labelSmall
                              ?.copyWith(color: scheme.error),
                        ),
                    ],
                  ),
                ),
              ],
            ),
          ),
        );
      },
    );
  }

  Widget _componentChip(BuildContext context, String name, double value) {
    final scheme = Theme.of(context).colorScheme;
    final color = value >= 70
        ? scheme.primaryContainer
        : value >= 40
            ? scheme.secondaryContainer
            : scheme.surfaceContainerHighest;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
      decoration: BoxDecoration(
        color: color,
        borderRadius: BorderRadius.circular(6),
      ),
      child: Text(
        '${name.replaceAll("_", " ")} ${value.toStringAsFixed(0)}',
        style: Theme.of(context).textTheme.labelSmall,
      ),
    );
  }

  // ------------------------------------------------------------- assets tab
  Widget _publishingTab(
      BuildContext context, AppState state, ProjectSummary project) {
    final rows = state.publications[widget.projectId] ?? const <PublicationRecord>[];
    Future<void> run(Future<String?> Function() action) async {
      final error = await action();
      if (!context.mounted || error == null) return;
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(error)));
    }

    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        InfoCard(
          title: 'Publications',
          icon: Icons.smart_display_outlined,
          actions: [
            TextButton.icon(
              onPressed: () => state.loadPublications(widget.projectId),
              icon: const Icon(Icons.refresh, size: 16),
              label: const Text('Refresh'),
            ),
          ],
          child: rows.isEmpty
              ? const Text(
                  'No publication records yet. Every upload is recorded here '
                  'before the first byte is sent, including failures.',
                  style: TextStyle(fontSize: 12),
                )
              : Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    for (final record in rows) ...[
                      Padding(
                        padding: const EdgeInsets.symmetric(vertical: 6),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Row(
                              children: [
                                Chip(
                                  label: Text(record.stateLabel),
                                  visualDensity: VisualDensity.compact,
                                ),
                                const SizedBox(width: 8),
                                Expanded(
                                  child: Text(record.title,
                                      overflow: TextOverflow.ellipsis,
                                      style: const TextStyle(
                                          fontWeight: FontWeight.w600)),
                                ),
                              ],
                            ),
                            if (record.url != null)
                              SelectableText(record.url!,
                                  style: const TextStyle(fontSize: 12)),
                            if (record.publishAt != null)
                              Text('Scheduled: ${record.publishAt}',
                                  style: const TextStyle(fontSize: 12)),
                            if (record.errorMessage != null)
                              Text(
                                '${record.errorCode}: ${record.errorMessage}',
                                style: TextStyle(
                                    fontSize: 12,
                                    color: Theme.of(context)
                                        .colorScheme
                                        .error),
                              ),
                            Wrap(
                              spacing: 8,
                              children: [
                                if (record.accepted)
                                  TextButton(
                                    onPressed: () => run(() => state
                                        .pollPublication(
                                            widget.projectId, record)),
                                    child: const Text('Check status'),
                                  ),
                                if (record.canRetry &&
                                    !record.accepted &&
                                    !record.isLive)
                                  TextButton(
                                    onPressed: () => run(() => state
                                        .retryPublication(
                                            widget.projectId, record)),
                                    child: const Text('Retry'),
                                  ),
                                if (record.canCancel)
                                  TextButton(
                                    onPressed: () => run(() => state
                                        .cancelPublication(
                                            widget.projectId, record)),
                                    child: const Text('Cancel'),
                                  ),
                              ],
                            ),
                          ],
                        ),
                      ),
                      if (record != rows.last) const Divider(),
                    ],
                  ],
                ),
        ),
      ],
    );
  }

  Widget _assetsTab(BuildContext context, AppState state, ProjectSummary project) {
    final assets = state.assets[widget.projectId];
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        InfoCard(
          title: 'Asset registry',
          icon: Icons.inventory_2_outlined,
          actions: [
            TextButton.icon(
              onPressed: state.loadingAssets
                  ? null
                  : () => state.loadAssets(widget.projectId),
              icon: const Icon(Icons.refresh, size: 16),
              label: const Text('Refresh'),
            ),
          ],
          child: assets == null
              ? const Center(
                  child: Padding(
                    padding: EdgeInsets.all(12),
                    child: CircularProgressIndicator(),
                  ),
                )
              : assets.isEmpty
                  ? const Text(
                      'No assets registered yet. Files appear here as soon as '
                      'media is imported, audio is extracted or a clip is '
                      'rendered; the registry never copies files.',
                      style: TextStyle(fontSize: 12),
                    )
                  : Column(
                      children: [
                        for (final asset in assets)
                          _assetRow(context, state, asset),
                      ],
                    ),
        ),
      ],
    );
  }

  Widget _assetRow(BuildContext context, AppState state, CreatorAsset asset) {
    final scheme = Theme.of(context).colorScheme;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(
            asset.isMissing
                ? Icons.report_gmailerrorred
                : Icons.description_outlined,
            size: 18,
            color: asset.isMissing ? scheme.error : scheme.onSurfaceVariant,
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(asset.originalFilename, overflow: TextOverflow.ellipsis),
                Text(
                  '${asset.typeLabel} · '
                  '${asset.isMissing ? "MISSING" : formatBytes(asset.sizeBytes)}'
                  ' · ${asset.relpath}',
                  style: Theme.of(context).textTheme.bodySmall,
                  overflow: TextOverflow.ellipsis,
                ),
              ],
            ),
          ),
          IconButton(
            tooltip: 'Delete asset file',
            onPressed: () => _confirmDeleteAsset(context, state, asset),
            icon: const Icon(Icons.delete_outline, size: 18),
          ),
        ],
      ),
    );
  }

  Future<void> _confirmDeleteAsset(
      BuildContext context, AppState state, CreatorAsset asset) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: const Text('Delete asset?'),
        content: Text(
          'This deletes ${asset.originalFilename} from the workspace. '
          'The registry record is removed with it. This cannot be undone.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(false),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () => Navigator.of(dialogContext).pop(true),
            child: const Text('Delete file'),
          ),
        ],
      ),
    );
    if (confirmed == true) {
      await state.deleteAsset(widget.projectId, asset);
    }
  }

  // ----------------------------------------------------------- research tab
  Widget _researchTab(BuildContext context, AppState state, ProjectSummary project) {
    final research = state.researchDocs[widget.projectId];
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        InfoCard(
          title: 'Topics',
          icon: Icons.lightbulb_outline,
          actions: [
            TextButton.icon(
              key: const Key('projectAddTopic'),
              onPressed: () => _addTopic(context, state),
              icon: const Icon(Icons.add, size: 16),
              label: const Text('Add topic'),
            ),
          ],
          child: research == null
              ? const Center(
                  child: Padding(
                    padding: EdgeInsets.all(12),
                    child: CircularProgressIndicator(),
                  ),
                )
              : research.topics.isEmpty
                  ? const Text(
                      'No topics yet. Topics anchor notes, sources and ideas '
                      'for this project. Discover real sources in the Content '
                      'Research section, or add a topic here.',
                      style: TextStyle(fontSize: 12),
                    )
                  : Column(
                      children: [
                        for (final topic in research.topics)
                          ListTile(
                            dense: true,
                            contentPadding: EdgeInsets.zero,
                            title: Text(topic.title),
                            subtitle: Text(
                              [
                                topic.statusLabel,
                                if (topic.summary.isNotEmpty) topic.summary,
                              ].join(' · '),
                            ),
                            trailing: IconButton(
                              tooltip: 'Delete topic',
                              icon: const Icon(Icons.close, size: 16),
                              onPressed: () => state.deleteResearchItem(
                                  widget.projectId, 'topics', topic.id),
                            ),
                          ),
                      ],
                    ),
        ),
        const SizedBox(height: 12),
        InfoCard(
          title: 'Notes',
          icon: Icons.notes_outlined,
          actions: [
            TextButton.icon(
              onPressed: () => _addNote(context, state),
              icon: const Icon(Icons.add, size: 16),
              label: const Text('Add note'),
            ),
          ],
          child: (research?.notes.isEmpty ?? true)
              ? const Text(
                  'No notes yet. Notes are your own observations; nothing here '
                  'is generated.',
                  style: TextStyle(fontSize: 12),
                )
              : Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    for (final note in research!.notes)
                      ListTile(
                        dense: true,
                        contentPadding: EdgeInsets.zero,
                        title: Text(note['text']?.toString() ?? ''),
                        subtitle: Text([
                          if ((note['topic_id']?.toString() ?? '').isNotEmpty)
                            'topic ${note['topic_id']}',
                          note['created_at']?.toString() ?? '',
                        ].where((s) => s.isNotEmpty).join(' · ')),
                        trailing: IconButton(
                          tooltip: 'Delete note',
                          icon: const Icon(Icons.close, size: 16),
                          onPressed: () => state.deleteResearchItem(
                              widget.projectId, 'notes',
                              note['id']?.toString() ?? ''),
                        ),
                      ),
                  ],
                ),
        ),
        const SizedBox(height: 12),
        InfoCard(
          title: 'Sources, evidence, ideas and narratives',
          icon: Icons.travel_explore,
          child: Text(
            'Searches: ${research?.searches.length ?? 0} · '
            'Sources: ${research?.sources.length ?? 0} · '
            'Evidence: ${research?.evidence.length ?? 0} · '
            'Reports: ${research?.reports.length ?? 0} · '
            'Ideas: ${research?.ideas.length ?? 0} · '
            'Narratives: ${research?.narratives.length ?? 0}',
            style: const TextStyle(fontSize: 12),
          ),
        ),
      ],
    );
  }

  Future<void> _addTopic(BuildContext context, AppState state) async {
    final controller = TextEditingController();
    final title = await showDialog<String>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: const Text('New topic'),
        content: TextField(
          key: const Key('projectTopicTitle'),
          controller: controller,
          autofocus: true,
          decoration: const InputDecoration(labelText: 'Topic title'),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(),
            child: const Text('Cancel'),
          ),
          FilledButton(
            key: const Key('projectTopicSubmit'),
            onPressed: () =>
                Navigator.of(dialogContext).pop(controller.text.trim()),
            child: const Text('Add'),
          ),
        ],
      ),
    );
    if (title != null && title.isNotEmpty) {
      await state.addResearchTopic(widget.projectId, title);
    }
  }

  Future<void> _addNote(BuildContext context, AppState state) async {
    final controller = TextEditingController();
    final text = await showDialog<String>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: const Text('New note'),
        content: TextField(
          controller: controller,
          autofocus: true,
          minLines: 3,
          maxLines: 6,
          decoration: const InputDecoration(labelText: 'Note'),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () =>
                Navigator.of(dialogContext).pop(controller.text.trim()),
            child: const Text('Save'),
          ),
        ],
      ),
    );
    if (text != null && text.isNotEmpty) {
      await state.addResearchNote(widget.projectId, text);
    }
  }
}
