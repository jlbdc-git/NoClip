import 'dart:async';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../models/models.dart';
import '../../state/app_state.dart';
import '../widgets/common.dart';

/// Batch processing (Phase 6): the persistent job queue.
///
/// Everything on this page is measured, never estimated: throughput is
/// source seconds divided by real wall-clock work time, and the resource
/// panel is a live `system.info` reading. A failed job is shown with its
/// real error and can be retried without disturbing the rest of the queue.
class BatchPage extends StatefulWidget {
  const BatchPage({super.key});

  @override
  State<BatchPage> createState() => _BatchPageState();
}

class _BatchPageState extends State<BatchPage> {
  Timer? _poll;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final state = context.read<AppState>();
      state.refreshProjects();
      state.refreshQueue();
      state.refreshQueueStats();
    });
    // Job events drive the UI; this slow poll only refreshes the live
    // machine readings (CPU/RAM/GPU) while the page is open.
    _poll = Timer.periodic(const Duration(seconds: 5), (_) {
      if (mounted) context.read<AppState>().refreshQueueStats();
    });
  }

  @override
  void dispose() {
    _poll?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final jobs = state.queueJobs;
    final pending = jobs.where((j) => j.isPending).toList();
    final finished = jobs.where((j) => j.isTerminal).toList();

    return Scaffold(
      appBar: AppBar(
        title: const Text('Batch processing'),
        actions: [
          IconButton(
            tooltip: 'Refresh',
            onPressed: () {
              context.read<AppState>().refreshQueue();
              context.read<AppState>().refreshQueueStats();
            },
            icon: const Icon(Icons.refresh),
          ),
          IconButton(
            tooltip: state.queuePaused
                ? 'Resume the queue'
                : 'Pause the queue',
            onPressed: () => context.read<AppState>().setQueuePaused(!state.queuePaused),
            icon: Icon(state.queuePaused ? Icons.play_arrow : Icons.pause),
          ),
          const SizedBox(width: 8),
        ],
      ),
      floatingActionButton: FloatingActionButton.extended(
        onPressed: () => _openAddSheet(context),
        icon: const Icon(Icons.playlist_add),
        label: const Text('Add work'),
      ),
      body: RefreshIndicator(
        onRefresh: () => context.read<AppState>().refreshQueue().then((_) {}),
        child: ListView(
          padding: const EdgeInsets.fromLTRB(16, 16, 16, 96),
          children: [
            _ThroughputCard(state: state),
            const SizedBox(height: 12),
            _ResourceCard(state: state),
            const SizedBox(height: 12),
            InfoCard(
              title: state.queuePaused
                  ? 'Queue (paused - nothing new starts)'
                  : 'Queue (${pending.length} waiting)',
              icon: Icons.playlist_play,
              actions: [
                if (finished.isNotEmpty)
                  TextButton.icon(
                    onPressed: () =>
                        context.read<AppState>().clearFinishedQueueJobs(),
                    icon: const Icon(Icons.cleaning_services_outlined, size: 18),
                    label: Text('Clear ${finished.length} done'),
                  ),
              ],
              child: jobs.isEmpty
                  ? const Padding(
                      padding: EdgeInsets.symmetric(vertical: 8),
                      child: Text(
                        'The queue is empty. Add work to render several clips '
                        'back to back - it survives closing the app.',
                      ),
                    )
                  : Column(
                      children: [
                        for (final job in pending)
                          _QueueRow(
                            job: job,
                            position: pending.indexOf(job),
                            pendingCount: pending.length,
                          ),
                        if (finished.isNotEmpty) ...[
                          const Divider(height: 24),
                          Align(
                            alignment: Alignment.centerLeft,
                            child: Text(
                              'Finished',
                              style: Theme.of(context)
                                  .textTheme
                                  .labelMedium
                                  ?.copyWith(
                                    color: Theme.of(context)
                                        .colorScheme
                                        .onSurfaceVariant,
                                  ),
                            ),
                          ),
                          const SizedBox(height: 4),
                          for (final job in finished)
                            _QueueRow(
                              job: job,
                              position: -1,
                              pendingCount: pending.length,
                            ),
                        ],
                      ],
                    ),
            ),
            if (state.queueDbPath.isNotEmpty) ...[
              const SizedBox(height: 12),
              Text(
                'Queue database: ${state.queueDbPath}',
                style: Theme.of(context).textTheme.bodySmall?.copyWith(
                      fontFamily: 'monospace',
                      color: Theme.of(context).colorScheme.onSurfaceVariant,
                    ),
              ),
            ],
          ],
        ),
      ),
    );
  }

  void _openAddSheet(BuildContext context) {
    final state = context.read<AppState>();
    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      builder: (_) => ChangeNotifierProvider<AppState>.value(
        value: state,
        child: const _AddQueueWorkSheet(),
      ),
    );
  }
}

/// Throughput figures: only what the engine actually measured.
class _ThroughputCard extends StatelessWidget {
  const _ThroughputCard({required this.state});

  final AppState state;

  @override
  Widget build(BuildContext context) {
    final stats = state.queueStats;
    final scheme = Theme.of(context).colorScheme;
    final speedLabel = stats?.speedLabel ?? 'not measured yet';
    final subtitle = stats == null || stats.speedX == null
        ? 'Throughput appears once a job has processed real media.'
        : '${stats.completedMediaS.toStringAsFixed(1)}s of source video '
            'in ${stats.completedWorkS.toStringAsFixed(1)}s of work.';

    return InfoCard(
      title: 'Throughput (measured)',
      icon: Icons.speed,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            speedLabel,
            style: Theme.of(context).textTheme.headlineSmall?.copyWith(
                  color: scheme.primary,
                  fontWeight: FontWeight.w600,
                ),
          ),
          const SizedBox(height: 4),
          Text(subtitle, style: Theme.of(context).textTheme.bodySmall),
          const SizedBox(height: 12),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              _Chip('queued ${stats?.countOf('queued') ?? 0}'),
              _Chip('running ${stats?.countOf('running') ?? 0}'),
              _Chip('paused ${stats?.countOf('paused') ?? 0}'),
              _Chip('done ${stats?.countOf('completed') ?? 0}'),
              _Chip('failed ${stats?.countOf('failed') ?? 0}'),
              _Chip('cancelled ${stats?.countOf('cancelled') ?? 0}'),
            ],
          ),
          if (stats != null && stats.pending > 0) ...[
            const SizedBox(height: 12),
            KeyValueRow(
              keyLabel: 'Still queued',
              value: '${stats.pendingMediaS.toStringAsFixed(1)}s of source video',
            ),
            KeyValueRow(
              keyLabel: 'Estimated remaining',
              value: stats.etaS == null
                  // No measured speed yet: say so instead of guessing.
                  ? 'unknown (no measured throughput yet)'
                  : 'about ${_formatDuration(stats.etaS!)} at the measured speed',
            ),
          ],
          if (stats != null && stats.speedSamples > 1) ...[
            KeyValueRow(
              keyLabel: 'Per-job speed',
              value: 'fastest ${stats.fastestX?.toStringAsFixed(2) ?? '-'}x, '
                  'slowest ${stats.slowestX?.toStringAsFixed(2) ?? '-'}x '
                  '(${stats.speedSamples} samples)',
            ),
          ],
        ],
      ),
    );
  }
}

/// The live machine panel: real readings, nulls where a value is unknown.
class _ResourceCard extends StatelessWidget {
  const _ResourceCard({required this.state});

  final AppState state;

  @override
  Widget build(BuildContext context) {
    final system = state.systemInfo;
    return InfoCard(
      title: 'Machine',
      icon: Icons.memory,
      actions: [
        TextButton.icon(
          onPressed: () => context.read<AppState>().refreshQueueStats(),
          icon: const Icon(Icons.refresh, size: 18),
          label: const Text('Now'),
        ),
      ],
      child: system == null
          ? const Text('Reading the machine...')
          : Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                MetricBar(
                  label: 'CPU',
                  valuePct: system.cpu.usagePct,
                  caption: system.cpu.usagePct == null
                      ? 'usage unavailable'
                      : '${system.cpu.usagePct!.toStringAsFixed(0)}% '
                          'of ${system.cpu.coresLogical ?? '?'} logical cores',
                ),
                MetricBar(
                  label: 'RAM',
                  valuePct: system.ram.usagePct,
                  caption: system.ram.totalMb == null
                      ? 'usage unavailable'
                      : '${_formatMb(system.ram.usedMb ?? 0)} of '
                          '${_formatMb(system.ram.totalMb!)}',
                ),
                for (final gpu in system.gpus)
                  MetricBar(
                    label: (gpu.name ?? '').isEmpty ? 'GPU' : gpu.name!,
                    valuePct: gpu.utilizationPct?.toDouble(),
                    caption: gpu.vramTotalMb == null
                        ? 'VRAM unknown'
                        : '${_formatMb(gpu.vramUsedMb ?? 0)} of '
                            '${_formatMb(gpu.vramTotalMb!)} VRAM',
                  ),
                if (system.volumes.isNotEmpty)
                  MetricBar(
                    label: 'Workspace disk',
                    valuePct: system.volumes.first.usagePct,
                    caption: system.volumes.first.freeGb == null
                        ? 'free space unknown'
                        : '${_formatGb(system.volumes.first.freeGb!)} free '
                            'of ${_formatGb(system.volumes.first.totalGb ?? 0)}',
                  ),
              ],
            ),
    );
  }
}

class _QueueRow extends StatelessWidget {
  const _QueueRow({
    required this.job,
    required this.position,
    required this.pendingCount,
  });

  final JobInfo job;
  final int position;
  final int pendingCount;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final color = switch (job.status) {
      'completed' => Colors.green.shade600,
      'failed' => scheme.error,
      'cancelled' => scheme.outline,
      'paused' => scheme.tertiary,
      'running' => scheme.primary,
      _ => scheme.onSurfaceVariant,
    };

    final details = <String>[
      job.type,
      if (job.attempts > 0) 'attempt ${job.attempts}',
      if (job.workS > 0) '${job.workS.toStringAsFixed(1)}s work',
      if (job.mediaS > 0) '${job.mediaS.toStringAsFixed(1)}s media',
      if (job.speedLabel != null) job.speedLabel!,
    ];

    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Padding(
            padding: const EdgeInsets.only(top: 3, right: 10),
            child: Icon(_iconFor(job.status), size: 20, color: color),
          ),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        job.message.isEmpty ? job.status : job.message,
                        overflow: TextOverflow.ellipsis,
                        style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                              fontWeight: FontWeight.w600,
                            ),
                      ),
                    ),
                    Text(
                      job.status,
                      style: Theme.of(context).textTheme.labelSmall?.copyWith(
                            color: color,
                          ),
                    ),
                  ],
                ),
                const SizedBox(height: 2),
                Text(
                  details.join(' · '),
                  style: Theme.of(context).textTheme.bodySmall?.copyWith(
                        color: scheme.onSurfaceVariant,
                      ),
                ),
                if (job.error != null) ...[
                  const SizedBox(height: 2),
                  Text(
                    '${job.errorCode ?? 'ERROR'}: ${job.error}',
                    style: Theme.of(context)
                        .textTheme
                        .bodySmall
                        ?.copyWith(color: scheme.error),
                  ),
                ],
                if (job.status == 'running') ...[
                  const SizedBox(height: 6),
                  ClipRRect(
                    borderRadius: BorderRadius.circular(4),
                    child: LinearProgressIndicator(
                      value: (job.progressPct / 100).clamp(0.0, 1.0),
                      minHeight: 4,
                    ),
                  ),
                ],
                const SizedBox(height: 2),
                _JobActions(
                  job: job,
                  position: position,
                  pendingCount: pendingCount,
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  static IconData _iconFor(String status) => switch (status) {
        'completed' => Icons.check_circle_outline,
        'failed' => Icons.error_outline,
        'cancelled' => Icons.block,
        'paused' => Icons.pause_circle_outline,
        'running' => Icons.play_circle_outline,
        _ => Icons.schedule,
      };
}

class _JobActions extends StatelessWidget {
  const _JobActions({
    required this.job,
    required this.position,
    required this.pendingCount,
  });

  final JobInfo job;
  final int position;
  final int pendingCount;

  @override
  Widget build(BuildContext context) {
    final state = context.read<AppState>();
    final buttons = <Widget>[];

    if (job.isPending) {
      buttons.add(_action(
        context,
        icon: job.status == 'paused' ? Icons.play_arrow : Icons.pause,
        tooltip: job.status == 'paused' ? 'Resume' : 'Pause',
        onPressed: () => job.status == 'paused'
            ? state.resumeQueueJob(job.id)
            : state.pauseQueueJob(job.id),
      ));
      buttons.add(_action(
        context,
        icon: Icons.close,
        tooltip: 'Cancel',
        onPressed: () => state.cancelQueueJob(job.id),
      ));
      if (job.status == 'queued') {
        final canMoveUp = position > 0;
        final canMoveDown = position >= 0 && position < pendingCount - 1;
        buttons.add(_action(
          context,
          icon: Icons.arrow_upward,
          tooltip: 'Run earlier',
          onPressed: canMoveUp
              ? () => state.reorderQueueJob(job.id, position - 1)
              : null,
        ));
        buttons.add(_action(
          context,
          icon: Icons.arrow_downward,
          tooltip: 'Run later',
          onPressed: canMoveDown
              ? () => state.reorderQueueJob(job.id, position + 1)
              : null,
        ));
      }
    } else if (job.status == 'running') {
      buttons.add(_action(
        context,
        icon: Icons.pause,
        tooltip: 'Pause when possible',
        onPressed: () => state.pauseQueueJob(job.id),
      ));
      buttons.add(_action(
        context,
        icon: Icons.close,
        tooltip: 'Cancel',
        onPressed: () => state.cancelQueueJob(job.id),
      ));
    } else if (job.canRetry) {
      buttons.add(_action(
        context,
        icon: Icons.refresh,
        tooltip: 'Retry',
        onPressed: () => state.retryQueueJob(job.id),
      ));
    }

    return Row(children: buttons);
  }

  static Widget _action(
    BuildContext context, {
    required IconData icon,
    required String tooltip,
    required Future<bool> Function()? onPressed,
  }) {
    return IconButton(
      icon: Icon(icon, size: 18),
      tooltip: tooltip,
      visualDensity: VisualDensity.compact,
      onPressed: onPressed == null ? null : () => onPressed(),
    );
  }
}

/// Add one unit of work, or a whole project's clips at once.
class _AddQueueWorkSheet extends StatefulWidget {
  const _AddQueueWorkSheet();

  @override
  State<_AddQueueWorkSheet> createState() => _AddQueueWorkSheetState();
}

class _AddQueueWorkSheetState extends State<_AddQueueWorkSheet> {
  String? _projectId;
  String _type = 'render';
  bool _busy = false;

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final projects = state.projects.where((p) => !p.isCorrupt).toList();
    final clips = _projectId == null
        ? const <ClipCandidate>[]
        : (state.clips[_projectId!]?.candidates ?? const [])
            .where((c) => c.selected)
            .toList();
    final canQueue = switch (_type) {
      'render' => clips.isNotEmpty,
      'edit_render' => _projectId != null,
      _ => _projectId != null,
    };

    return SafeArea(
      child: Padding(
        padding: EdgeInsets.only(
          left: 16,
          right: 16,
          top: 16,
          bottom: MediaQuery.of(context).viewInsets.bottom + 16,
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('Add batch work',
                style: Theme.of(context).textTheme.titleMedium),
            const SizedBox(height: 12),
            DropdownButtonFormField<String>(
              initialValue: _projectId,
              isExpanded: true,
              decoration: const InputDecoration(
                labelText: 'Project',
                border: OutlineInputBorder(),
              ),
              items: [
                for (final project in projects)
                  DropdownMenuItem(
                    value: project.id,
                    child: Text(project.name, overflow: TextOverflow.ellipsis),
                  ),
              ],
              onChanged: (value) {
                setState(() => _projectId = value);
                if (value != null) {
                  // The user may arrive here without opening the Clip Finder,
                  // so load the project's clips for the render option.
                  unawaited(context.read<AppState>().loadClips(value));
                }
              },
            ),
            const SizedBox(height: 12),
            Wrap(
              spacing: 8,
              runSpacing: 4,
              children: [
                for (final option in const [
                  ('render', 'Render clips', Icons.movie_outlined),
                  ('edit_render', 'Render edit', Icons.movie_creation_outlined),
                  ('transcribe', 'Transcribe', Icons.record_voice_over_outlined),
                  ('discover', 'Discover', Icons.auto_awesome_outlined),
                ])
                  ChoiceChip(
                    label: Text(option.$2),
                    avatar: Icon(option.$3, size: 18),
                    selected: _type == option.$1,
                    onSelected: (_) => setState(() => _type = option.$1),
                  ),
              ],
            ),
            const SizedBox(height: 12),
            Text(
              _type == 'render'
                  ? (clips.isEmpty
                      ? 'This project has no discovered clips yet. Run clip '
                          'discovery first, or pick another job type.'
                      : '${clips.length} selected clip(s) will be queued, one '
                          'render each, in clip order.')
                  : switch (_type) {
                      'edit_render' =>
                        'Every enabled segment of the current edit is rendered '
                            'and joined into one file.',
                      'transcribe' =>
                        'Speech-to-text runs on the imported audio with the '
                            'local model.',
                      _ =>
                        'Clip discovery scores the transcript into candidate '
                            'clips.',
                    },
              style: Theme.of(context).textTheme.bodySmall,
            ),
            const SizedBox(height: 16),
            Row(
              mainAxisAlignment: MainAxisAlignment.end,
              children: [
                TextButton(
                  onPressed: _busy ? null : () => Navigator.pop(context),
                  child: const Text('Cancel'),
                ),
                const SizedBox(width: 8),
                FilledButton.icon(
                  onPressed: !canQueue || _busy
                      ? null
                      : () => _submit(state, clips),
                  icon: _busy
                      ? const SizedBox(
                          width: 16,
                          height: 16,
                          child: CircularProgressIndicator(strokeWidth: 2),
                        )
                      : const Icon(Icons.playlist_add),
                  label: Text(_type == 'render'
                      ? 'Queue ${clips.length} render(s)'
                      : 'Queue 1 job'),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _submit(AppState state, List<ClipCandidate> clips) async {
    setState(() => _busy = true);
    final requests = _type == 'render'
        ? [
            for (final clip in clips)
              QueueRequest(
                type: 'render',
                projectId: _projectId!,
                params: {
                  'clip_id': clip.id,
                  // An estimate for the ETA only; the engine measures the real
                  // figure when the job runs.
                  'media_seconds': clip.durationS,
                },
              ),
          ]
        : [QueueRequest(type: _type, projectId: _projectId!)];
    final ok = await state.enqueueQueue(requests);
    if (!mounted) return;
    setState(() => _busy = false);
    if (ok) Navigator.pop(context);
  }
}

class _Chip extends StatelessWidget {
  const _Chip(this.label);

  final String label;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(12),
        color: Theme.of(context).colorScheme.surfaceContainerHighest,
      ),
      child: Text(label, style: Theme.of(context).textTheme.labelSmall),
    );
  }
}

String _formatMb(int mb) => mb >= 1024 ? '${(mb / 1024).toStringAsFixed(1)} GB'
    : '$mb MB';

String _formatGb(double gb) => '${gb.toStringAsFixed(0)} GB';

String _formatDuration(double seconds) {
  if (seconds < 60) return '${seconds.toStringAsFixed(0)}s';
  final minutes = seconds ~/ 60;
  final rest = (seconds % 60).round();
  return '${minutes}m ${rest}s';
}