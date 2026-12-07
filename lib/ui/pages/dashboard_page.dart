import 'dart:async';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../engine/engine_gateway.dart';
import '../../models/models.dart';
import '../../state/app_state.dart';
import '../widgets/common.dart';

/// The creator dashboard. Every number here is derived from state the engine
/// persisted (projects, the durable queue, the review hub, the publish
/// ledger's review status, YouTube grant status). When a store has not been
/// loaded yet the card says so — it never invents a count or a "recent"
/// activity row.
class DashboardPage extends StatefulWidget {
  const DashboardPage({super.key, required this.onNavigate});

  /// Navigates by SECTION label, with an optional tab label.
  final void Function(String section, [String? tab]) onNavigate;

  @override
  State<DashboardPage> createState() => _DashboardPageState();
}

class _DashboardPageState extends State<DashboardPage> {
  Timer? _refreshTimer;

  @override
  void initState() {
    super.initState();
    _refreshTimer = Timer.periodic(const Duration(seconds: 5), (_) {
      final state = context.read<AppState>();
      if (state.engineStatus == EngineStatus.running &&
          !state.refreshingSystem &&
          mounted) {
        state.refreshSystem();
      }
    });
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      final state = context.read<AppState>();
      state.loadReviewHub();
      state.refreshQueue();
      state.refreshYouTubeStatus();
      state.refreshAnalytics();
      state.loadProjectOverviews();
    });
  }

  @override
  void dispose() {
    _refreshTimer?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    return Scaffold(
      appBar: AppBar(title: const Text('Dashboard')),
      body: _buildBody(context, state),
    );
  }

  Widget _buildBody(BuildContext context, AppState state) {
    if (state.initializing) {
      return const Center(child: CircularProgressIndicator());
    }
    final view = _ProductionView.of(state);
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        if (state.engineError != null) _ErrorBanner(message: state.engineError!),
        if (state.lastNotice != null) _NoticeBanner(message: state.lastNotice!),
        if (view.activeProjects == 0 && view.published == 0)
          _gettingStartedCard(context, state),
        _quickActionsCard(context, state, view),
        _statusCard(context, view),
        _processingCard(context, state, view),
        if (view.failedJobs.isNotEmpty || view.failedRenders > 0)
          _failureCard(context, state, view),
        _publishingCard(context, state, view),
        _activityCard(context, view),
        _projectOverviewCard(context, state),
        _projectsCard(context, state),
        _engineCard(context, state),
        if (state.systemInfo != null) _systemCard(context, state),
        _storageCard(context, state),
        const SizedBox(height: 24),
      ],
    );
  }

  void _go(AppState state, String section, [String? tab]) {
    state.setError(null);
    widget.onNavigate(section, tab);
  }

  Widget _gettingStartedCard(BuildContext context, AppState state) {
    return InfoCard(
      title: 'Start here',
      icon: Icons.rocket_launch_outlined,
      actions: [
        TextButton(
          onPressed: () => _go(state, 'Settings', 'Diagnostics'),
          child: const Text('Run diagnostics'),
        ),
      ],
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            'NoClip turns one video into vertical clips. You stay in control '
            'of the cut and every publish.'),
          const SizedBox(height: 10),
          const _StartStep(
            number: '1',
            text: 'Choose a video and press START AI PROCESSING.',
          ),
          const _StartStep(
            number: '2',
            text: 'Watch the clip render, then approve or reject it in review.',
          ),
          const _StartStep(
            number: '3',
            text: 'Publish only when you are ready. YouTube is optional.',
          ),
          const SizedBox(height: 10),
          FilledButton.icon(
            onPressed: () => _go(state, 'Create Clips', 'Clip Workflow'),
            icon: const Icon(Icons.add_to_queue),
            label: const Text('Choose a video'),
          ),
        ],
      ),
    );
  }

  Widget _quickActionsCard(
      BuildContext context, AppState state, _ProductionView view) {
    final scheme = Theme.of(context).colorScheme;
    return InfoCard(
      title: 'Quick actions',
      icon: Icons.bolt,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Expanded(
                child: FilledButton.icon(
                  onPressed: () => _go(state, 'Create Clips', 'Clip Workflow'),
                  icon: const Icon(Icons.auto_awesome),
                  label: const Text('Create clips', overflow: TextOverflow.ellipsis),
                ),
              ),
              const SizedBox(width: 10),
              Expanded(
                child: FilledButton.tonalIcon(
                  onPressed: () =>
                      _go(state, 'Review & Edit', 'Video Review'),
                  icon: const Icon(Icons.smart_display),
                  label: Text(
                    view.awaitingReview > 0
                        ? 'Review videos (${view.awaitingReview})'
                        : 'Review videos',
                    overflow: TextOverflow.ellipsis,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          Text(
            '${view.approved} approved · ${view.awaitingReview} awaiting review · '
            '${view.published} published',
            style: Theme.of(context)
                .textTheme
                .bodySmall
                ?.copyWith(color: scheme.onSurfaceVariant),
          ),
        ],
      ),
    );
  }

  /// Counts come from the stores that actually own them: projects for active
  /// projects, the review hub for review/publish states, the durable queue
  /// for processing and failures.
  Widget _statusCard(BuildContext context, _ProductionView view) {
    final tiles = <Widget>[
      _statTile(context, 'Active projects', view.activeProjects,
          Icons.folder_outlined,
          () => widget.onNavigate('Projects & Videos', 'Projects')),
      _statTile(context, 'Awaiting review', view.awaitingReview,
          Icons.rate_review_outlined,
          () => widget.onNavigate('Review & Edit', 'Video Review')),
      _statTile(context, 'Ready to publish', view.approved,
          Icons.cloud_upload_outlined,
          () => widget.onNavigate('Publish', 'YouTube')),
      _statTile(context, 'Published', view.published, Icons.public,
          () => widget.onNavigate('Publish', 'YouTube')),
      _statTile(context, 'Processing', view.processing,          Icons.sync, () => widget.onNavigate('Create Clips', 'Batch')),
      _statTile(context, 'Failed jobs', view.failedJobs.length + view.failedRenders,
          Icons.error_outline, () => widget.onNavigate('Create Clips', 'Batch')),
    ];
    return InfoCard(
      title: 'Production status',
      icon: Icons.fact_check_outlined,
      actions: [
        IconButton(
          tooltip: 'Refresh from the engine',
          onPressed: () {
            final state = context.read<AppState>();
            state.loadReviewHub();
            state.refreshQueue();
            state.refreshYouTubeStatus();
            state.refreshAnalytics();
          },
          icon: const Icon(Icons.refresh),
        ),
      ],
      // A Wrap, not a GridView: the card already lives in the dashboard's
      // ListView, and a nested scrollable would compete with it.
      child: LayoutBuilder(
        builder: (context, constraints) {
          final columns = constraints.maxWidth >= 760 ? 6 : 3;
          final tileWidth = (constraints.maxWidth - (columns - 1) * 8) / columns;
          return Wrap(
            spacing: 8,
            runSpacing: 4,
            children: [
              for (final tile in tiles)
                SizedBox(width: tileWidth, child: tile),
            ],
          );
        },
      ),
    );
  }

  Widget _statTile(BuildContext context, String label, int value,
      IconData icon, VoidCallback onTap) {
    final scheme = Theme.of(context).colorScheme;
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(8),
      child: Padding(
        padding: const EdgeInsets.all(8),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            Icon(icon, size: 18, color: scheme.primary),
            const SizedBox(height: 6),
            Text('$value', style: Theme.of(context).textTheme.titleLarge),
            Text(
              label,
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: Theme.of(context).textTheme.bodySmall,
            ),
          ],
        ),
      ),
    );
  }

  Widget _processingCard(
      BuildContext context, AppState state, _ProductionView view) {
    final active = [
      ...view.running,
      ...view.queued,
    ].take(5).toList();
    return InfoCard(
      title: 'Processing jobs',
      icon: Icons.pending_actions_outlined,
      actions: [
        TextButton(
          onPressed: () => _go(state, 'Create Clips', 'Batch'),
          child: const Text('Open Batch'),
        ),
      ],
      child: active.isEmpty
          ? Text(
              state.queueStats == null
                  ? 'Queue state not loaded yet.'
                  : 'Nothing is processing right now.',
              style: Theme.of(context).textTheme.bodySmall,
            )
          : Column(
              children: [
                for (final job in active)
                  Padding(
                    padding: const EdgeInsets.symmetric(vertical: 4),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            Expanded(
                              child: Text(
                                '${_jobTypeLabel(job.type)} · '
                                '${view.projectName(job.projectId)}',
                                overflow: TextOverflow.ellipsis,
                              ),
                            ),
                            Text(
                              job.status == 'running'
                                  ? '${job.progressPct.toStringAsFixed(0)}%'
                                  : job.status,
                              style: Theme.of(context).textTheme.bodySmall,
                            ),
                          ],
                        ),
                        const SizedBox(height: 4),
                        LinearProgressIndicator(
                          value: job.status == 'running'
                              ? (job.progressPct / 100).clamp(0.0, 1.0)
                              : null,
                          minHeight: 4,
                        ),
                        if (job.message.isNotEmpty)
                          Text(
                            job.message,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: Theme.of(context).textTheme.bodySmall,
                          ),
                      ],
                    ),
                  ),
              ],
            ),
    );
  }

  Widget _failureCard(
      BuildContext context, AppState state, _ProductionView view) {
    final scheme = Theme.of(context).colorScheme;
    final jobs = view.failedJobs;
    return InfoCard(
      title: 'Failed jobs',
      icon: Icons.error_outline,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          for (final job in jobs.take(5))
            ListTile(
              contentPadding: EdgeInsets.zero,
              dense: true,
              leading: Icon(Icons.warning_amber, color: scheme.error, size: 20),
              title: Text(
                '${_jobTypeLabel(job.type)} · ${view.projectName(job.projectId)}',
                overflow: TextOverflow.ellipsis,
              ),
              subtitle: Text(
                job.error ?? job.message,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
              ),
              trailing: job.canRetry
                  ? TextButton(
                      onPressed: () => state.retryQueueJob(job.id),
                      child: const Text('Retry'),
                    )
                  : null,
            ),
          if (view.failedRenders > 0)
            Padding(
              padding: const EdgeInsets.only(top: 4),
              child: Text(
                '${view.failedRenders} render(s) failed QC or encoding. '
                'Open Video Review to inspect them.',
                style: Theme.of(context).textTheme.bodySmall,
              ),
            ),
        ],
      ),
    );
  }

  Widget _publishingCard(
      BuildContext context, AppState state, _ProductionView view) {
    final youtube = state.youTubeStatus;
    final publishFailed = state.analyticsReport?.publishing['publish_failed'];
    final status = youtube == null
        ? 'YouTube status not loaded yet.'
        : youtube.connected
            ? 'Connected${youtube.channelTitle != null ? " as ${youtube.channelTitle}" : ""}'
            : youtube.configured
                ? 'Not connected (${youtube.status})'
                : 'Not configured (no OAuth client)';
    return InfoCard(
      title: 'Publishing',
      icon: Icons.cloud_upload_outlined,
      actions: [
        TextButton(
          onPressed: () => _go(state, 'Publish', 'YouTube'),
          child: const Text('Open Publishing'),
        ),
      ],
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          KeyValueRow(keyLabel: 'YouTube', value: status),
          KeyValueRow(
            keyLabel: 'Ready (approved)',
            value: '${view.approved}',
          ),
          KeyValueRow(keyLabel: 'Published', value: '${view.published}'),
          if (publishFailed is num)
            KeyValueRow(keyLabel: 'Publish failures', value: '$publishFailed'),
          const SizedBox(height: 4),
          Text(
            'Only renders with an approved review are offered for upload. '
            'Nothing is published automatically unless automatic posting is '
            'enabled and confirmed.',
            style: Theme.of(context).textTheme.bodySmall,
          ),
        ],
      ),
    );
  }

  Widget _activityCard(BuildContext context, _ProductionView view) {
    return InfoCard(
      title: 'Recent activity',
      icon: Icons.history,
      child: view.activity.isEmpty
          ? const Text('No persisted activity yet.')
          : Column(
              children: [
                for (final event in view.activity)
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    dense: true,
                    leading: Icon(event.icon, size: 18),
                    title: Text(event.text, overflow: TextOverflow.ellipsis),
                    trailing: Text(
                      event.when,
                      style: Theme.of(context).textTheme.bodySmall,
                    ),
                  ),
              ],
            ),
    );
  }

  Widget _engineCard(BuildContext context, AppState state) {
    final info = state.engineInfo;
    return InfoCard(
      title: 'Local Engine',
      icon: Icons.memory,
      actions: [
        IconButton(
          tooltip: 'Restart engine',
          onPressed: state.isBusy ? null : () => state.restartEngine(),
          icon: const Icon(Icons.refresh),
        ),
        IconButton(
          tooltip: 'Reload engine info',
          onPressed: state.engineStatus == EngineStatus.running
              ? () => state.reloadEngineInfo()
              : null,
          icon: const Icon(Icons.sync),
        ),
      ],
      child: info == null
          ? Text(
              state.engineStatus == EngineStatus.running
                  ? 'Engine is running; info not loaded yet.'
                  : 'Engine is not running. Check Diagnostics for setup problems.',
              style: Theme.of(context).textTheme.bodySmall,
            )
          : Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                KeyValueRow(
                    keyLabel: 'Engine',
                    value: 'v${info.engineVersion} (protocol v${info.protocolVersion})'),
                KeyValueRow(keyLabel: 'Python', value: info.pythonVersion),
                KeyValueRow(keyLabel: 'PID', value: '${info.pid}'),
                KeyValueRow(
                    keyLabel: 'Uptime', value: '${info.uptimeS.toStringAsFixed(0)} s'),
                KeyValueRow(keyLabel: 'Workspace', value: info.dataRoot, mono: true),
                KeyValueRow(
                    keyLabel: 'Metrics source',
                    value: info.psutilAvailable
                        ? 'psutil (live)'
                        : 'fallback (no CPU% - run: python -m pip install -r engine/requirements.txt)'),
              ],
            ),
    );
  }

  Widget _systemCard(BuildContext context, AppState state) {
    final system = state.systemInfo!;
    final cpu = system.cpu;
    final ram = system.ram;
    return InfoCard(
      title: 'System Resources',
      icon: Icons.speed,
      actions: [
        IconButton(
          tooltip: 'Refresh now',
          onPressed: state.refreshingSystem ? null : () => state.refreshSystem(),
          icon: const Icon(Icons.refresh),
        ),
      ],
      child: Column(
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  [
                    cpu.name ?? 'Unknown CPU',
                    if (cpu.coresLogical != null) '${cpu.coresLogical} threads',
                  ].join(' · '),
                  style: Theme.of(context).textTheme.bodySmall,
                  overflow: TextOverflow.ellipsis,
                ),
              ),
            ],
          ),
          MetricBar(
            label: 'CPU',
            valuePct: cpu.usagePct,
            caption: cpu.usagePct == null
                ? 'n/a (psutil missing)'
                : '${cpu.usagePct!.toStringAsFixed(0)}% used',
          ),
          MetricBar(
            label: 'RAM',
            valuePct: ram.usagePct,
            caption: ram.totalMb == null
                ? 'unknown'
                : '${formatBytes(ram.usedMb! * 1024 * 1024)} / ${formatBytes(ram.totalMb! * 1024 * 1024)}',
          ),
          for (final gpu in system.gpus)
            MetricBar(
              label: 'GPU',
              valuePct: gpu.utilizationPct?.toDouble(),
              caption: [
                if (gpu.name != null) gpu.name!,
                if (gpu.vramTotalMb != null)
                  'VRAM ${formatBytes((gpu.vramUsedMb ?? 0) * 1024 * 1024)}/${formatBytes(gpu.vramTotalMb! * 1024 * 1024)}',
                if (gpu.utilizationPct != null) '${gpu.utilizationPct}% util',
              ].join(' · '),
            ),
          if (system.gpus.isEmpty)
            const Align(
              alignment: Alignment.centerLeft,
              child: Padding(
                padding: EdgeInsets.symmetric(vertical: 4),
                child: Text('No GPU detected - CPU processing will be used.',
                    style: TextStyle(fontStyle: FontStyle.italic)),
              ),
            ),
        ],
      ),
    );
  }

  Widget _storageCard(BuildContext context, AppState state) {
    final stats = state.storageStats;
    return InfoCard(
      title: 'Workspace Storage',
      icon: Icons.folder,
      actions: [
        IconButton(
          tooltip: 'Refresh',
          onPressed: () => state.refreshStorage(),
          icon: const Icon(Icons.refresh),
        ),
        IconButton(
          tooltip: 'Open workspace in Explorer',
          onPressed: () => state.openFolder(''),
          icon: const Icon(Icons.open_in_new),
        ),
      ],
      child: stats == null
          ? const Text('Storage stats not loaded.')
          : Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                KeyValueRow(keyLabel: 'Total used', value: formatBytes(stats.totalBytes)),
                if (stats.freeBytes != null)
                  KeyValueRow(
                      keyLabel: 'Free on drive', value: formatBytes(stats.freeBytes!)),
                const SizedBox(height: 8),
                Wrap(
                  spacing: 6,
                  runSpacing: 6,
                  children: [
                    for (final dir in stats.perDir.where((d) => d.files > 0))
                      _dirChip(context, dir, state),
                  ],
                ),
                if (stats.perDir.every((d) => d.files == 0))
                  Text(
                    'All workspace folders are empty. Create a project to begin.',
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
              ],
            ),
    );
  }

  Widget _dirChip(BuildContext context, DirStat dir, AppState state) {
    return ActionChip(
      avatar: const Icon(Icons.folder_open, size: 16),
      label: Text('${dir.name} · ${formatBytes(dir.bytes)} · ${dir.files} files'),
      onPressed: () => state.openFolder(dir.name),
    );
  }

  /// Per-project production state, computed engine-side from the durable
  /// queue, the canonical review store, the asset registry and the publish
  /// ledger. Rows with no work at all are omitted, so an empty workspace shows
  /// an honest empty state instead of zeroes for every project.
  Widget _projectOverviewCard(BuildContext context, AppState state) {
    final rows = state.projectOverviews
        .where((overview) =>
            overview.activeJobs > 0 ||
            overview.failedJobs > 0 ||
            overview.pendingReview > 0 ||
            overview.approvedOutputs > 0 ||
            overview.publishedOutputs > 0 ||
            overview.assets > 0)
        .take(6)
        .toList();
    return InfoCard(
      title: 'Projects at a glance',
      icon: Icons.dashboard_customize_outlined,
      actions: [
        TextButton(
          onPressed: () => state.loadProjectOverviews(),
          child: const Text('Refresh'),
        ),
      ],
      child: rows.isEmpty
          ? Text(
              state.projectOverviews.isEmpty
                  ? 'No project activity recorded yet.'
                  : 'Projects exist but none has jobs, reviews, assets or '
                      'publications yet.',
              style: const TextStyle(fontSize: 12),
            )
          : Column(
              children: [
                for (final overview in rows)
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    dense: true,
                    title: Text(overview.name,
                        overflow: TextOverflow.ellipsis),
                    subtitle: Text(
                      [
                        if (overview.activeJobs > 0)
                          '${overview.activeJobs} active job(s)',
                        if (overview.failedJobs > 0)
                          '${overview.failedJobs} failed',
                        '${overview.pendingReview} pending review',
                        '${overview.approvedOutputs} approved',
                        '${overview.publishedOutputs} published',
                        '${overview.assets} asset(s)'
                            '${overview.missingAssets > 0 ? " · ${overview.missingAssets} missing" : ""}',
                      ].join(' · '),
                      overflow: TextOverflow.ellipsis,
                    ),
                    trailing: overview.failedJobs > 0
                        ? Icon(Icons.error_outline,
                            size: 18,
                            color: Theme.of(context).colorScheme.error)
                        : null,
                    onTap: () => _go(state, 'Projects & Videos', 'Projects'),
                  ),
              ],
            ),
    );
  }

  Widget _projectsCard(BuildContext context, AppState state) {
    final recent = state.projects.take(5).toList();
    return InfoCard(
      title: 'Recent Projects',
      icon: Icons.movie_filter_outlined,
      actions: [
        TextButton(
          onPressed: () => _go(state, 'Projects & Videos', 'Projects'),
          child: const Text('View all'),
        ),
      ],
      child: recent.isEmpty
          ? const Text('No projects yet.')
          : Column(
              children: [
                for (final project in recent)
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    dense: true,
                    leading: Icon(
                      project.isCorrupt ? Icons.warning_amber : Icons.folder_outlined,
                      size: 20,
                      color: project.isCorrupt
                          ? Theme.of(context).colorScheme.error
                          : null,
                    ),
                    title: Text(project.name, overflow: TextOverflow.ellipsis),
                    subtitle: Text(
                      project.isCorrupt
                          ? 'Unreadable (project.json corrupt)'
                          : '${project.status} · updated ${project.updatedAt}',
                      overflow: TextOverflow.ellipsis,
                    ),
                    onTap: () => _go(state, 'Projects & Videos', 'Projects'),
                  ),
              ],
            ),
    );
  }

  static String _jobTypeLabel(String type) {
    switch (type) {
      case 'discover':
        return 'Clip discovery';
      case 'render':
        return 'Render';
      case 'transcribe':
        return 'Transcription';
      case 'edit_render':
        return 'Edit render';
      case 'youtube_publish':
        return 'YouTube upload';
      default:
        return type.isEmpty ? 'Job' : type;
    }
  }
}

/// A read-only snapshot of the persisted creator state, so the cards never
/// each recompute (or disagree about) the same counts.
class _StartStep extends StatelessWidget {
  const _StartStep({required this.number, required this.text});

  final String number;
  final String text;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 3),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Container(
            width: 22,
            height: 22,
            alignment: Alignment.center,
            decoration: BoxDecoration(
              color: scheme.secondaryContainer,
              shape: BoxShape.circle,
            ),
            child: Text(
              number,
              style: Theme.of(context).textTheme.labelSmall?.copyWith(
                    color: scheme.onSecondaryContainer,
                    fontWeight: FontWeight.w700,
                  ),
            ),
          ),
          const SizedBox(width: 8),
          Expanded(child: Text(text)),
        ],
      ),
    );
  }
}

class _ProductionView {
  _ProductionView({
    required this.activeProjects,
    required this.awaitingReview,
    required this.approved,
    required this.published,
    required this.failedRenders,
    required this.running,
    required this.queued,
    required this.failedJobs,
    required this.activity,
    required this.projectsById,
  });

  final int activeProjects;
  final int awaitingReview;
  final int approved;
  final int published;
  final int failedRenders;
  final List<JobInfo> running;
  final List<JobInfo> queued;
  final List<JobInfo> failedJobs;
  final List<_ActivityEvent> activity;
  final Map<String, ProjectSummary> projectsById;

  int get processing => running.length + queued.length;

  String projectName(String projectId) {
    if (projectId.isEmpty) return 'no project';
    final project = projectsById[projectId];
    if (project != null) return project.name;
    return projectId;
  }

  static _ProductionView of(AppState state) {
    final projectsById = {for (final project in state.projects) project.id: project};
    final running =
        state.queueJobs.where((job) => job.status == 'running').toList();
    final queued = state.queueJobs
        .where((job) => job.status == 'queued' || job.status == 'paused')
        .toList();
    final failedJobs =
        state.queueJobs.where((job) => job.status == 'failed').toList();
    final events = <_ActivityEvent>[
      for (final job in state.queueJobs.where((job) => job.isTerminal).take(10))
        _ActivityEvent(
          when: _shortTime(job.finishedAtFallback),
          text: '${_DashboardPageState._jobTypeLabel(job.type)} '
              '${job.status} · ${projectsById[job.projectId]?.name ?? job.projectId}',
          icon: job.status == 'completed'
              ? Icons.check_circle_outline
              : Icons.error_outline,
        ),
      for (final project in state.projects.take(10))
        _ActivityEvent(
          when: _shortTime(project.updatedAt),
          text: 'Project updated · ${project.name}',
          icon: Icons.folder_outlined,
        ),
    ]..sort((a, b) => b.when.compareTo(a.when));
    return _ProductionView(
      activeProjects: state.projects
          .where((project) => !project.isArchived && !project.isCorrupt)
          .length,
      awaitingReview:
          state.reviewHub.where((item) => item.status == 'ready_review').length,
      approved: state.reviewHub.where((item) => item.status == 'approved').length,
      published: state.reviewHub.where((item) => item.status == 'published').length,
      failedRenders:
          state.reviewHub.where((item) => item.status == 'failed').length,
      running: running,
      queued: queued,
      failedJobs: failedJobs,
      activity: events.take(6).toList(),
      projectsById: projectsById,
    );
  }

  static String _shortTime(String iso) {
    if (iso.isEmpty) return '';
    return iso.length >= 16 ? iso.substring(0, 16).replaceFirst('T', ' ') : iso;
  }
}

class _ActivityEvent {
  const _ActivityEvent({required this.when, required this.text, required this.icon});

  final String when;
  final String text;
  final IconData icon;
}

class _ErrorBanner extends StatelessWidget {
  const _ErrorBanner({required this.message});

  final String message;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Container(
      width: double.infinity,
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: scheme.errorContainer,
        borderRadius: BorderRadius.circular(8),
      ),
      child: Row(
        children: [
          Icon(Icons.error_outline, color: scheme.onErrorContainer),
          const SizedBox(width: 10),
          Expanded(
            child: SelectableText(
              message,
              style: TextStyle(color: scheme.onErrorContainer),
            ),
          ),
        ],
      ),
    );
  }
}

class _NoticeBanner extends StatelessWidget {
  const _NoticeBanner({required this.message});

  final String message;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Container(
      width: double.infinity,
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: scheme.secondaryContainer,
        borderRadius: BorderRadius.circular(8),
      ),
      child: Text(message, style: TextStyle(color: scheme.onSecondaryContainer)),
    );
  }
}
