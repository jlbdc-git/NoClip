import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../models/analytics_models.dart';
import '../../models/models.dart';
import '../../state/app_state.dart';
import '../widgets/common.dart';

/// Milestone E creator dashboard + the existing local workspace counters.
/// Every creator number comes from persisted YouTube API snapshots; absent
/// metrics render as unavailable, never as a fabricated zero.
class AnalyticsPage extends StatefulWidget {
  const AnalyticsPage({super.key});

  @override
  State<AnalyticsPage> createState() => _AnalyticsPageState();
}

class _AnalyticsPageState extends State<AnalyticsPage> {
  String _sort = 'views';
  String _groupBy = 'projects';
  Timer? _syncPoll;
  int _polls = 0;

  @override
  void initState() {
    super.initState();
    Future.microtask(() {
      if (!mounted) return;
      final state = context.read<AppState>();
      state.refreshAnalytics();
      state.refreshCreatorDashboard();
      state.refreshCreatorAnalyticsStatus();
    });
  }

  @override
  void dispose() {
    _syncPoll?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final report = state.analyticsReport;

    return Scaffold(
      appBar: AppBar(
        title: const Text('Analytics'),
        actions: [
          if (state.loadingCreatorDashboard)
            const Padding(
              padding: EdgeInsets.symmetric(horizontal: 10),
              child: Center(
                child: SizedBox(
                  width: 16,
                  height: 16,
                  child: CircularProgressIndicator(strokeWidth: 2),
                ),
              ),
            ),
          IconButton(
            tooltip: 'Sync YouTube analytics',
            onPressed: () => _startSync(state),
            icon: const Icon(Icons.sync),
          ),
          Padding(
            padding: const EdgeInsets.only(right: 16),
            child: IconButton(
              tooltip: 'Recompute from the current workspace state',
              onPressed: state.loadingAnalytics
                  ? null
                  : () => _refreshAll(state),
              icon: state.loadingAnalytics
                  ? const SizedBox(
                      width: 16,
                      height: 16,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    )
                  : const Icon(Icons.refresh),
            ),
          ),
        ],
      ),
      body: RefreshIndicator(
        onRefresh: () => _refreshAll(state),
        child: ListView(
          padding: const EdgeInsets.all(16),
          children: [
            _creatorSection(context, state),
            const SizedBox(height: 20),
            _workspaceSection(context, state, report),
          ],
        ),
      ),
    );
  }

  Future<void> _refreshAll(AppState state) async {
    await Future.wait([
      state.refreshAnalytics(),
      state.refreshCreatorDashboard(),
      state.refreshCreatorAnalyticsStatus(),
    ]);
  }

  Future<void> _startSync(AppState state) async {
    final result = await state.startCreatorAnalyticsSync();
    if (!mounted) return;
    if (result == null) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            state.creatorAnalyticsError ??
                'Could not start analytics synchronization.',
          ),
        ),
      );
      return;
    }
    if (result['started'] != true) {
      final reason = result['reason']?.toString();
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            reason == 'already_running'
                ? 'Analytics synchronization is already running.'
                : 'Analytics synchronization did not start.',
          ),
        ),
      );
      return;
    }
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('Analytics synchronization started.')),
    );
    _pollSync(state);
  }

  void _pollSync(AppState state) {
    _syncPoll?.cancel();
    _polls = 0;
    _syncPoll = Timer.periodic(const Duration(seconds: 3), (timer) async {
      _polls++;
      await state.refreshCreatorAnalyticsStatus();
      await state.refreshCreatorDashboard();
      final sync = state.creatorAnalyticsStatus?['sync'];
      final syncState = sync is Map ? sync['state']?.toString() : null;
      if (!mounted ||
          _polls > 40 ||
          syncState == 'success' ||
          syncState == 'partial' ||
          syncState == 'failed' ||
          syncState == 'auth_required') {
        timer.cancel();
        _syncPoll = null;
      }
    });
  }

  Future<void> _selectPeriod(AppState state, int days) async {
    state.analyticsPeriodDays = days;
    state.analyticsCustomStart = null;
    state.analyticsCustomEnd = null;
    state.analyticsRetention = null;
    await state.refreshCreatorDashboard(days: days);
  }

  Future<void> _selectCustomRange(AppState state) async {
    final now = DateTime.now();
    final first = DateTime(now.year - 2);
    final picked = await showDateRangePicker(
      context: context,
      firstDate: first,
      lastDate: now,
      initialDateRange: DateTimeRange(
        start: now.subtract(const Duration(days: 27)),
        end: now,
      ),
      helpText: 'Custom analytics period',
    );
    if (picked == null || !mounted) return;
    String text(DateTime value) =>
        '${value.year.toString().padLeft(4, '0')}-'
        '${value.month.toString().padLeft(2, '0')}-'
        '${value.day.toString().padLeft(2, '0')}';
    state.analyticsCustomStart = text(picked.start);
    state.analyticsCustomEnd = text(picked.end);
    state.analyticsPeriodDays = 0;
    await state.refreshCreatorDashboard(
      start: state.analyticsCustomStart,
      end: state.analyticsCustomEnd,
    );
  }

  // ------------------------------------------------------------- creator UI
  Widget _creatorSection(BuildContext context, AppState state) {
    final dashboard = state.creatorDashboard;
    final status = state.creatorAnalyticsStatus;
    final syncRaw = dashboard?.sync.isNotEmpty == true
        ? dashboard!.sync
        : status?['sync'];
    final Map? sync = syncRaw is Map ? syncRaw : null;
    final configured = status?['configured'] == true;
    final connected = status?['connected'] == true;

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            Text(
              'Creator performance',
              style: Theme.of(context).textTheme.headlineSmall,
            ),
            const SizedBox(width: 8),
            if (connected)
              const Chip(
                visualDensity: VisualDensity.compact,
                label: Text('YouTube connected'),
              ),
          ],
        ),
        const SizedBox(height: 4),
        Text(
          'Channel totals include all YouTube traffic for the selected '
          'period. Video, project and topic tables include only videos linked '
          'through NoClip\'s publication ledger.',
          style: Theme.of(context).textTheme.bodySmall,
        ),
        const SizedBox(height: 10),
        _syncBanner(context, state, sync, configured, connected),
        if (state.creatorAnalyticsError != null) ...[
          const SizedBox(height: 8),
          _errorCard(context, state.creatorAnalyticsError!),
        ],
        if (dashboard == null)
          _creatorEmpty(context, state, configured, connected)
        else ...[
          const SizedBox(height: 10),
          _periodSelector(context, state, dashboard),
          if (state.loadingCreatorDashboard)
            const Padding(
              padding: EdgeInsets.only(top: 8),
              child: LinearProgressIndicator(minHeight: 2),
            ),
          if (dashboard.empty)
            const SizedBox(
              height: 260,
              child: EmptyState(
                icon: Icons.query_stats,
                title: 'No creator analytics yet',
                message:
                    'Sync the connected channel to collect real performance '
                    'data. Nothing is estimated or filled in.',
              ),
            )
          else ...[
            const SizedBox(height: 12),
            _overview(context, dashboard),
            const SizedBox(height: 12),
            _trendCard(context, dashboard),
            const SizedBox(height: 12),
            _insights(context, dashboard),
            const SizedBox(height: 12),
            _videos(context, state, dashboard),
            const SizedBox(height: 12),
            _retention(context, state, dashboard),
            const SizedBox(height: 12),
            _groups(context, dashboard),
          ],
        ],
      ],
    );
  }

  Widget _syncBanner(
    BuildContext context,
    AppState state,
    Map? sync,
    bool configured,
    bool connected,
  ) {
    final syncState = sync?['state']?.toString() ?? 'not_synced';
    final lastSuccess = sync?['last_success_at']?.toString();
    final error = sync?['last_error'];
    final errorMap = error is Map ? error : null;
    final (color, icon, title) = switch (syncState) {
      'running' => (Colors.blue, Icons.sync, 'Synchronizing…'),
      'success' => (
        Colors.green,
        Icons.check_circle,
        'Synchronization complete',
      ),
      'partial' => (
        Colors.orange,
        Icons.warning_amber,
        'Synchronization completed partially',
      ),
      'auth_required' => (Colors.red, Icons.lock, 'Permission required'),
      'failed' => (Colors.red, Icons.error_outline, 'Synchronization failed'),
      'not_synced' => (Colors.grey, Icons.cloud_off, 'Not synced yet'),
      _ => (Colors.grey, Icons.info_outline, syncState),
    };
    final detail =
        errorMap?['message']?.toString() ??
        (!configured
            ? 'Add a YouTube OAuth desktop client in Settings.'
            : !connected
            ? 'Connect a channel in Publishing to grant read access.'
            : lastSuccess == null
            ? 'Run a sync to collect real YouTube analytics.'
            : 'Last successful sync: $lastSuccess');
    return Card(
      color: color.withValues(alpha: 0.08),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
        child: Row(
          children: [
            Icon(icon, color: color),
            const SizedBox(width: 10),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    title,
                    style: const TextStyle(fontWeight: FontWeight.w600),
                  ),
                  Text(detail, style: Theme.of(context).textTheme.bodySmall),
                  if (sync?['next_retry_at'] != null && syncState == 'failed')
                    Text(
                      'Next retry: ${sync!['next_retry_at']}',
                      style: Theme.of(context).textTheme.bodySmall,
                    ),
                ],
              ),
            ),
            TextButton(
              onPressed: syncState == 'running'
                  ? null
                  : () => _startSync(state),
              child: Text(syncState == 'running' ? 'Running' : 'Sync now'),
            ),
          ],
        ),
      ),
    );
  }

  Widget _creatorEmpty(
    BuildContext context,
    AppState state,
    bool configured,
    bool connected,
  ) {
    if (state.loadingCreatorDashboard) {
      return const Padding(
        padding: EdgeInsets.all(24),
        child: Center(child: CircularProgressIndicator()),
      );
    }
    final title = !configured
        ? 'YouTube OAuth is not configured'
        : !connected
        ? 'Connect a channel to collect analytics'
        : 'No analytics collected yet';
    final message = !configured
        ? 'Add your Google desktop OAuth client in Settings. Analytics reuses '
              'the same credential vault as publishing.'
        : !connected
        ? 'The analytics read grants are added when you connect the '
              'channel in Publishing. Existing upload-only grants must be '
              'reconnected once.'
        : 'The channel is connected. Run Sync now to collect available '
              'metrics and build history.';
    return Padding(
      padding: const EdgeInsets.only(top: 12),
      child: Card(
        child: Padding(
          padding: const EdgeInsets.all(18),
          child: Column(
            children: [
              const Icon(Icons.insights_outlined, size: 36),
              const SizedBox(height: 8),
              Text(title, style: Theme.of(context).textTheme.titleMedium),
              const SizedBox(height: 4),
              Text(message, textAlign: TextAlign.center),
            ],
          ),
        ),
      ),
    );
  }

  Widget _periodSelector(
    BuildContext context,
    AppState state,
    CreatorDashboard dashboard,
  ) {
    final custom =
        state.analyticsCustomStart != null && state.analyticsCustomEnd != null;
    return Wrap(
      spacing: 8,
      runSpacing: 8,
      crossAxisAlignment: WrapCrossAlignment.center,
      children: [
        SegmentedButton<int>(
          segments: const [
            ButtonSegment(value: 7, label: Text('7D')),
            ButtonSegment(value: 28, label: Text('28D')),
            ButtonSegment(value: 90, label: Text('90D')),
            ButtonSegment(value: 365, label: Text('365D')),
          ],
          selected: {if (!custom) state.analyticsPeriodDays},
          emptySelectionAllowed: true,
          onSelectionChanged: (selection) {
            if (selection.isEmpty) return;
            _selectPeriod(state, selection.first);
          },
        ),
        OutlinedButton.icon(
          onPressed: state.loadingCreatorDashboard
              ? null
              : () => _selectCustomRange(state),
          icon: const Icon(Icons.date_range, size: 16),
          label: Text(
            custom
                ? '${state.analyticsCustomStart} – ${state.analyticsCustomEnd}'
                : 'Custom',
          ),
        ),
        Text(
          dashboard.period.label,
          style: Theme.of(context).textTheme.bodySmall,
        ),
      ],
    );
  }

  Widget _overview(BuildContext context, CreatorDashboard dashboard) {
    final total = dashboard.overview.channelTotal;
    final change = dashboard.overview.change;
    final cards = <Widget>[
      _metricCard(
        context,
        'Views',
        total['views'],
        change['views'],
        'Channel views in period',
      ),
      _metricCard(
        context,
        'Watch time',
        total['estimatedMinutesWatched'],
        change['estimatedMinutesWatched'],
        'Minutes watched',
        formatter: _minutes,
      ),
      _metricCard(
        context,
        'Likes',
        total['likes'],
        change['likes'],
        'Channel likes in period',
      ),
      _metricCard(
        context,
        'Comments',
        total['comments'],
        change['comments'],
        'Channel comments in period',
      ),
      _metricCard(
        context,
        'Videos published',
        dashboard.overview.publishedVideos,
        null,
        'Linked publication records',
      ),
      _metricCard(
        context,
        'Lifetime views',
        dashboard.overview.lifetimeViews,
        null,
        'Public Data API counter',
        formatter: _count,
        showChange: false,
      ),
    ];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Wrap(spacing: 10, runSpacing: 10, children: cards),
        const SizedBox(height: 6),
        Text(
          'Average view duration: '
          '${_duration(total['averageViewDuration'])}'
          ' · Average percentage viewed: '
          '${_percent(total['averageViewPercentage'])}'
          ' · Subscribers gained/lost: '
          '${_count(total['subscribersGained'])} / '
          '${_count(total['subscribersLost'])}'
          ' · Revenue: unavailable without YouTube monetary scope'
          ' · ${dashboard.overview.source}',
          style: Theme.of(context).textTheme.bodySmall,
        ),
      ],
    );
  }

  Widget _metricCard(
    BuildContext context,
    String label,
    num? value,
    MetricChange? change,
    String caption, {
    String Function(num?)? formatter,
    bool showChange = true,
  }) {
    final display = formatter != null ? formatter(value) : _count(value);
    final pct = change?.pct;
    final reason = change?.reason;
    return SizedBox(
      width: 190,
      child: Card(
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(label, style: Theme.of(context).textTheme.bodySmall),
              const SizedBox(height: 4),
              Text(display, style: Theme.of(context).textTheme.headlineSmall),
              if (showChange && change != null) ...[
                const SizedBox(height: 2),
                Text(
                  pct == null
                      ? (reason != null && reason.isNotEmpty
                            ? 'no comparison'
                            : 'n/a vs previous')
                      : '${pct >= 0 ? '+' : ''}${pct.toStringAsFixed(1)}% vs previous',
                  style: Theme.of(context).textTheme.bodySmall?.copyWith(
                    color: pct == null
                        ? null
                        : (pct >= 0 ? Colors.green : Colors.red),
                  ),
                ),
              ],
              Text(
                caption,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: Theme.of(context).textTheme.bodySmall,
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _trendCard(BuildContext context, CreatorDashboard dashboard) {
    final points = dashboard.trends;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text('Views trend', style: Theme.of(context).textTheme.titleMedium),
            Text(
              points.isEmpty
                  ? 'No daily channel observations are available for this '
                        'period.'
                  : '${points.length} reported day(s), from persisted YouTube '
                        'snapshots.',
              style: Theme.of(context).textTheme.bodySmall,
            ),
            const SizedBox(height: 10),
            SizedBox(
              height: 180,
              child: points.length < 2
                  ? const Center(
                      child: Text('Not enough days to draw a trend.'),
                    )
                  : CustomPaint(
                      painter: _TrendPainter(points),
                      size: Size.infinite,
                    ),
            ),
            if (points.isNotEmpty)
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Text(
                    points.first.date,
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
                  Text(
                    '${_count(points.last.views)} views on '
                    '${points.last.date}',
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
                ],
              ),
          ],
        ),
      ),
    );
  }

  Widget _insights(BuildContext context, CreatorDashboard dashboard) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              'Evidence-based insights',
              style: Theme.of(context).textTheme.titleMedium,
            ),
            Text(
              'Deterministic comparisons over the selected period. '
              'Correlation is not presented as causation.',
              style: Theme.of(context).textTheme.bodySmall,
            ),
            const SizedBox(height: 8),
            if (dashboard.insights.isEmpty)
              const Text('Insufficient data for insights in this period.')
            else
              ...dashboard.insights.map(
                (insight) => Container(
                  margin: const EdgeInsets.only(bottom: 8),
                  padding: const EdgeInsets.all(10),
                  decoration: BoxDecoration(
                    border: Border.all(color: Theme.of(context).dividerColor),
                    borderRadius: BorderRadius.circular(8),
                  ),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          Expanded(
                            child: Text(
                              insight.title,
                              style: const TextStyle(
                                fontWeight: FontWeight.w600,
                              ),
                            ),
                          ),
                          Chip(
                            visualDensity: VisualDensity.compact,
                            label: Text(insight.confidence),
                          ),
                        ],
                      ),
                      Text(insight.detail),
                      const SizedBox(height: 4),
                      Text(
                        'Period: ${insight.period}',
                        style: Theme.of(context).textTheme.bodySmall,
                      ),
                      Text(
                        'Calculation: ${insight.calculation}',
                        style: Theme.of(context).textTheme.bodySmall,
                      ),
                      if (insight.evidence['video_ids'] is List &&
                          (insight.evidence['video_ids'] as List).isNotEmpty)
                        Text(
                          'Evidence videos: ${(insight.evidence['video_ids'] as List).take(3).join(', ')}',
                          style: Theme.of(context).textTheme.bodySmall,
                        ),
                    ],
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }

  Widget _videos(
    BuildContext context,
    AppState state,
    CreatorDashboard dashboard,
  ) {
    final videos = List<VideoPerformance>.from(dashboard.videos);
    final comparator = switch (_sort) {
      'likes' => (
        VideoPerformance a,
        VideoPerformance b,
      ) => (b.metrics['likes'] ?? 0).compareTo(a.metrics['likes'] ?? 0),
      'comments' => (
        VideoPerformance a,
        VideoPerformance b,
      ) => (b.metrics['comments'] ?? 0).compareTo(a.metrics['comments'] ?? 0),
      'engagement' => (
        VideoPerformance a,
        VideoPerformance b,
      ) => (b.engagementRate ?? -1).compareTo(a.engagementRate ?? -1),
      'recent' => (
        VideoPerformance a,
        VideoPerformance b,
      ) => b.publishedAt.compareTo(a.publishedAt),
      'growth' => (
        VideoPerformance a,
        VideoPerformance b,
      ) => (b.growth.pct ?? -1e9).compareTo(a.growth.pct ?? -1e9),
      _ => (
        VideoPerformance a,
        VideoPerformance b,
      ) => (b.metrics['views'] ?? 0).compareTo(a.metrics['views'] ?? 0),
    };
    videos.sort(comparator);
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    'Video performance',
                    style: Theme.of(context).textTheme.titleMedium,
                  ),
                ),
                DropdownButton<String>(
                  value: _sort,
                  isDense: true,
                  items: const [
                    DropdownMenuItem(value: 'views', child: Text('Most views')),
                    DropdownMenuItem(value: 'likes', child: Text('Most likes')),
                    DropdownMenuItem(
                      value: 'comments',
                      child: Text('Most comments'),
                    ),
                    DropdownMenuItem(
                      value: 'engagement',
                      child: Text('Best engagement'),
                    ),
                    DropdownMenuItem(
                      value: 'recent',
                      child: Text('Most recent'),
                    ),
                    DropdownMenuItem(
                      value: 'growth',
                      child: Text('Largest growth'),
                    ),
                  ],
                  onChanged: (value) {
                    if (value != null) setState(() => _sort = value);
                  },
                ),
              ],
            ),
            Text(
              'Only videos recorded by NoClip\'s publication ledger. '
              'Metrics come from YouTube Analytics; unavailable values stay '
              'unavailable.',
              style: Theme.of(context).textTheme.bodySmall,
            ),
            const SizedBox(height: 8),
            if (videos.isEmpty)
              const Text('No linked videos have analytics in this period.')
            else
              ...videos.map((video) => _videoRow(context, video)),
          ],
        ),
      ),
    );
  }

  Widget _videoRow(BuildContext context, VideoPerformance video) {
    final unavailable = video.availability == 'unavailable';
    return Container(
      margin: const EdgeInsets.only(bottom: 8),
      padding: const EdgeInsets.all(9),
      decoration: BoxDecoration(
        border: Border.all(color: Theme.of(context).dividerColor),
        borderRadius: BorderRadius.circular(8),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          ClipRRect(
            borderRadius: BorderRadius.circular(6),
            child: SizedBox(
              width: 96,
              height: 54,
              child: video.thumbnail.isEmpty
                  ? const ColoredBox(
                      color: Colors.black12,
                      child: Icon(Icons.movie, size: 22),
                    )
                  : Image.network(
                      video.thumbnail,
                      fit: BoxFit.cover,
                      errorBuilder: (_, _, _) => const ColoredBox(
                        color: Colors.black12,
                        child: Icon(Icons.movie, size: 22),
                      ),
                    ),
            ),
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  video.title.isEmpty ? video.videoId : video.title,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(fontWeight: FontWeight.w600),
                ),
                Text(
                  [
                    if (video.projectName.isNotEmpty) video.projectName,
                    if (video.topic.isNotEmpty) video.topic,
                    if (video.publishedAt.isNotEmpty)
                      'published ${video.publishedAt.split('T').first}',
                    if (video.privacyStatus.isNotEmpty) video.privacyStatus,
                  ].join(' · '),
                  style: Theme.of(context).textTheme.bodySmall,
                ),
                if (unavailable)
                  Text(
                    video.unavailableReason.isEmpty
                        ? 'Video unavailable'
                        : video.unavailableReason,
                    style: TextStyle(
                      color: Theme.of(context).colorScheme.error,
                      fontSize: 12,
                    ),
                  )
                else
                  Wrap(
                    spacing: 12,
                    children: [
                      Text('Views ${_count(video.metrics['views'])}'),
                      Text('Likes ${_count(video.metrics['likes'])}'),
                      Text('Comments ${_count(video.metrics['comments'])}'),
                      Text(
                        'Watch ${_minutes(video.metrics['estimatedMinutesWatched'])}',
                      ),
                      Text(
                        'AVD ${_duration(video.metrics['averageViewDuration'])}',
                      ),
                      Text('Engagement ${_percent(video.engagementRate)}'),
                      Text(
                        video.growth.pct == null
                            ? 'Growth n/a'
                            : 'Growth ${video.growth.pct! >= 0 ? '+' : ''}'
                                  '${video.growth.pct!.toStringAsFixed(1)}%',
                      ),
                    ],
                  ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _retention(
    BuildContext context,
    AppState state,
    CreatorDashboard dashboard,
  ) {
    final retention = state.analyticsRetention ?? dashboard.retention;
    final top = dashboard.videos.isEmpty ? null : dashboard.videos.first;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              'Audience retention',
              style: Theme.of(context).textTheme.titleMedium,
            ),
            if (retention == null)
              Text(
                'Retention is fetched on demand because it is only supported '
                'for a single video per request. Top video: '
                '${top?.title ?? 'none'}.',
                style: Theme.of(context).textTheme.bodySmall,
              )
            else if (retention.availability != 'available')
              Text(
                retention.detail.isNotEmpty
                    ? retention.detail
                    : 'YouTube did not return retention data for this video '
                          'and period.',
                style: Theme.of(context).textTheme.bodySmall,
              )
            else ...[
              Text(
                '${retention.startDate} – ${retention.endDate} · '
                '${retention.points.length} reported point(s)',
              ),
              const SizedBox(height: 8),
              SizedBox(
                height: 120,
                child: CustomPaint(
                  painter: _RetentionPainter(retention.points),
                  size: Size.infinite,
                ),
              ),
            ],
            if (top != null)
              Align(
                alignment: Alignment.centerRight,
                child: TextButton(
                  onPressed: state.loadingAnalyticsRetention
                      ? null
                      : () => state.loadCreatorRetention(top.videoId),
                  child: Text(
                    state.loadingAnalyticsRetention
                        ? 'Loading…'
                        : 'Load retention for top video',
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }

  Widget _groups(BuildContext context, CreatorDashboard dashboard) {
    final groups = switch (_groupBy) {
      'topics' => dashboard.topics,
      'categories' => dashboard.categories,
      'periods' => dashboard.periods,
      _ => dashboard.projects,
    };
    final maxViews = groups.isEmpty
        ? 0.0
        : groups.map((group) => group.views.toDouble()).reduce(math.max);
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    'Compare performance',
                    style: Theme.of(context).textTheme.titleMedium,
                  ),
                ),
                DropdownButton<String>(
                  value: _groupBy,
                  isDense: true,
                  items: const [
                    DropdownMenuItem(
                      value: 'projects',
                      child: Text('Projects'),
                    ),
                    DropdownMenuItem(value: 'topics', child: Text('Topics')),
                    DropdownMenuItem(
                      value: 'categories',
                      child: Text('Categories'),
                    ),
                    DropdownMenuItem(
                      value: 'periods',
                      child: Text('Publish periods'),
                    ),
                  ],
                  onChanged: (value) {
                    if (value != null) setState(() => _groupBy = value);
                  },
                ),
              ],
            ),
            Text(switch (_groupBy) {
              'periods' =>
                'Linked videos grouped by publication month. This is not '
                    'the channel\'s lifetime total.',
              'topics' =>
                'Linked videos grouped by the first saved research topic on '
                    'their NoClip project.',
              'categories' =>
                'Linked videos grouped by their project\'s existing content '
                    'preset (NoClip has no separate category field).',
              _ =>
                'Linked videos grouped by NoClip project. Channel totals '
                    'above remain a separate number.',
            }, style: Theme.of(context).textTheme.bodySmall),
            const SizedBox(height: 8),
            if (groups.isEmpty)
              const Text('No linked groups have analytics in this period.')
            else
              ...groups
                  .take(12)
                  .map(
                    (group) => Padding(
                      padding: const EdgeInsets.symmetric(vertical: 5),
                      child: Row(
                        children: [
                          SizedBox(
                            width: 150,
                            child: Text(
                              group.label.isEmpty ? 'Unassigned' : group.label,
                              maxLines: 2,
                              overflow: TextOverflow.ellipsis,
                            ),
                          ),
                          Expanded(
                            child: ClipRRect(
                              borderRadius: BorderRadius.circular(4),
                              child: LinearProgressIndicator(
                                value: maxViews <= 0
                                    ? 0
                                    : group.views.toDouble() / maxViews,
                                minHeight: 8,
                              ),
                            ),
                          ),
                          const SizedBox(width: 10),
                          SizedBox(
                            width: 190,
                            child: Text(
                              '${_count(group.views)} views · '
                              '${group.videos} video(s) · '
                              '${_percent(group.engagementRate)} engagement',
                              textAlign: TextAlign.right,
                              style: Theme.of(context).textTheme.bodySmall,
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
          ],
        ),
      ),
    );
  }

  // ----------------------------------------------------------- workspace UI
  Widget _workspaceSection(
    BuildContext context,
    AppState state,
    AnalyticsReport? report,
  ) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const Divider(),
        const SizedBox(height: 6),
        Text(
          'Workspace analytics',
          style: Theme.of(context).textTheme.titleLarge,
        ),
        Text(
          'Local derived counts from projects, jobs, renders and publishes. '
          'These are not YouTube channel metrics.',
          style: Theme.of(context).textTheme.bodySmall,
        ),
        const SizedBox(height: 10),
        if (report == null)
          Text(
            state.loadingAnalytics
                ? 'Loading local workspace report…'
                : 'No workspace report loaded yet.',
          )
        else if (report.processing.isEmpty)
          const SizedBox(
            height: 260,
            child: EmptyState(
              icon: Icons.insights,
              title: 'Nothing to report yet',
              message:
                  'Counters appear here as soon as projects, jobs, renders or '
                  'publishes exist in the workspace.',
            ),
          )
        else ...[
          Text(
            'Computed ${report.generatedAt ?? ''} — all local, all derived',
            style: Theme.of(context).textTheme.bodySmall,
          ),
          const SizedBox(height: 12),
          _metricsCards(context, report.processing, report),
          const SizedBox(height: 12),
          _storageSection(context, report),
          const SizedBox(height: 12),
          Text(
            'Workspace analytics is 100% local: it derives counts from files '
            'the application already wrote.',
            style: Theme.of(context).textTheme.bodySmall,
          ),
        ],
      ],
    );
  }

  Widget _metric(BuildContext context, String label, String value) {
    return Expanded(
      child: Card(
        margin: const EdgeInsets.symmetric(horizontal: 4),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            mainAxisSize: MainAxisSize.min,
            children: [
              Text(value, style: Theme.of(context).textTheme.titleLarge),
              const SizedBox(height: 4),
              Text(
                label,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: Theme.of(context).textTheme.bodySmall,
              ),
            ],
          ),
        ),
      ),
    );
  }

  String _value(Map<String, num> map, String key) {
    final v = map[key];
    return v == null ? 'n/a' : '${v.toInt()}';
  }

  String _xValue(Map<String, dynamic> queue, String key) {
    final v = queue[key] as num?;
    return v == null ? 'not measured yet' : '${v.toStringAsFixed(2)}x';
  }

  Widget _metricsCards(
    BuildContext context,
    Map<String, num> p,
    AnalyticsReport report,
  ) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        LayoutBuilder(
          builder: (context, constraints) => Row(
            children: [
              _metric(context, 'Projects', _value(p, 'projects')),
              _metric(
                context,
                'Sources imported',
                _value(p, 'sources_imported'),
              ),
              _metric(
                context,
                'Transcripts ready',
                _value(p, 'transcripts_ready'),
              ),
              _metric(context, 'Clip documents', _value(p, 'clip_documents')),
            ],
          ),
        ),
        const SizedBox(height: 8),
        LayoutBuilder(
          builder: (context, constraints) => Row(
            children: [
              _metric(
                context,
                'Renders completed',
                _value(p, 'renders_completed'),
              ),
              _metric(context, 'Renders failed', _value(p, 'renders_failed')),
              _metric(context, 'Approvals', _value(p, 'review_approved')),
              _metric(context, 'Pending approvals', _value(p, 'review_other')),
            ],
          ),
        ),
        const SizedBox(height: 8),
        LayoutBuilder(
          builder: (context, constraints) => Row(
            children: [
              _metric(
                context,
                'Publishes',
                _value(report.publishing, 'published_total'),
              ),
              _metric(
                context,
                'Publish failures',
                _value(report.publishing, 'publish_failed'),
              ),
              _metric(
                context,
                'Campaigns',
                _value(report.campaigns, 'profiles'),
              ),
              _metric(
                context,
                'Attached projects',
                _value(report.campaigns, 'attached_projects'),
              ),
            ],
          ),
        ),
        const SizedBox(height: 8),
        Card(
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  'Processing throughput (measured only)',
                  style: Theme.of(context).textTheme.titleMedium,
                ),
                const SizedBox(height: 6),
                Text(
                  'Overall: ${_xValue(report.queue, 'throughput_x')}'
                  '  ·  fastest job: ${_xValue(report.queue, 'fastest_job_x')}',
                ),
                Text(
                  'Media processed: '
                  '${_s(report.queue, 'total_media_seconds')} s',
                ),
                Text('Work time: ${_s(report.queue, 'total_work_seconds')} s'),
              ],
            ),
          ),
        ),
      ],
    );
  }

  String _s(Map<String, dynamic> queue, String key) {
    final v = queue[key] as num?;
    if (v == null) return 'not measured yet';
    return v >= 100 ? v.toStringAsFixed(1) : v.toStringAsFixed(2);
  }

  Widget _storageSection(BuildContext context, AnalyticsReport report) {
    final dirs = report.perDir.toList();
    return Card(
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              'Storage (workspace)',
              style: Theme.of(context).textTheme.titleMedium,
            ),
            const SizedBox(height: 4),
            Text(
              report.dataRoot ?? 'n/a',
              style: Theme.of(context).textTheme.bodySmall,
            ),
            const Divider(),
            ...dirs.map(
              (dir) => Padding(
                padding: const EdgeInsets.symmetric(vertical: 2),
                child: Row(
                  children: [
                    Expanded(flex: 3, child: Text(dir.name)),
                    Expanded(
                      flex: 4,
                      child: Text(
                        dir.files == 0
                            ? 'empty'
                            : '${dir.files} file${dir.files == 1 ? '' : 's'}',
                      ),
                    ),
                    Expanded(
                      flex: 3,
                      child: Text(
                        dir.bytes == 0 ? '-' : formatBytes(dir.bytes),
                        textAlign: TextAlign.right,
                      ),
                    ),
                  ],
                ),
              ),
            ),
            const Divider(),
            Row(
              children: [
                const Expanded(child: Text('Disk free')),
                Text(
                  report.diskFreeBytes == null
                      ? 'n/a'
                      : formatBytes(report.diskFreeBytes!),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _errorCard(BuildContext context, String message) => Card(
    color: Theme.of(context).colorScheme.errorContainer,
    child: Padding(
      padding: const EdgeInsets.all(12),
      child: Row(
        children: [
          Icon(
            Icons.error_outline,
            color: Theme.of(context).colorScheme.onErrorContainer,
          ),
          const SizedBox(width: 8),
          Expanded(child: Text(message)),
        ],
      ),
    ),
  );

  // -------------------------------------------------------------- formatting
  String _count(num? value) {
    final number = value;
    if (number == null) return 'n/a';
    final rounded = number.round();
    final text = rounded.abs().toString();
    final buffer = StringBuffer();
    for (var index = 0; index < text.length; index++) {
      if (index > 0 && (text.length - index) % 3 == 0) buffer.write(',');
      buffer.write(text[index]);
    }
    return '${rounded < 0 ? '-' : ''}$buffer';
  }

  String _minutes(num? value) {
    if (value == null) return 'n/a';
    final minutes = value.toDouble();
    if (minutes >= 60) {
      final hours = minutes ~/ 60;
      final rest = (minutes % 60).round();
      return '${_count(hours)}h ${rest}m';
    }
    return '${minutes.toStringAsFixed(minutes < 10 ? 1 : 0)}m';
  }

  String _duration(num? seconds) {
    if (seconds == null) return 'n/a';
    final total = seconds.round();
    if (total >= 60) return '${total ~/ 60}m ${total % 60}s';
    return '${total}s';
  }

  String _percent(num? value) {
    if (value == null) return 'n/a';
    return '${value.toDouble().toStringAsFixed(value.abs() < 10 ? 2 : 1)}%';
  }
}

class _TrendPainter extends CustomPainter {
  _TrendPainter(this.points);

  final List<AnalyticsTrendPoint> points;

  @override
  void paint(Canvas canvas, Size size) {
    if (points.length < 2) return;
    final maxViews = points
        .map((point) => point.views.toDouble())
        .reduce(math.max)
        .clamp(1, double.infinity);
    final grid = Paint()
      ..color = Colors.grey.withValues(alpha: 0.25)
      ..strokeWidth = 1;
    for (var i = 0; i <= 3; i++) {
      final y = size.height * i / 3;
      canvas.drawLine(Offset(0, y), Offset(size.width, y), grid);
    }
    final line = Paint()
      ..color = const Color(0xFF4C8BF5)
      ..strokeWidth = 2
      ..style = PaintingStyle.stroke;
    final fill = Paint()
      ..color = const Color(0xFF4C8BF5).withValues(alpha: 0.16);
    final path = Path();
    final fillPath = Path()..moveTo(0, size.height);
    for (var index = 0; index < points.length; index++) {
      final x = size.width * index / (points.length - 1);
      final y =
          size.height -
          (points[index].views.toDouble() / maxViews) * (size.height - 8);
      if (index == 0) {
        path.moveTo(x, y);
      } else {
        path.lineTo(x, y);
      }
      fillPath.lineTo(x, y);
    }
    fillPath
      ..lineTo(size.width, size.height)
      ..close();
    canvas.drawPath(fillPath, fill);
    canvas.drawPath(path, line);
  }

  @override
  bool shouldRepaint(covariant _TrendPainter oldDelegate) =>
      oldDelegate.points != points;
}

class _RetentionPainter extends CustomPainter {
  _RetentionPainter(this.points);

  final List<RetentionPoint> points;

  @override
  void paint(Canvas canvas, Size size) {
    final usable = points
        .where(
          (point) =>
              point.elapsedRatio != null && point.audienceWatchRatio != null,
        )
        .toList();
    if (usable.length < 2) return;
    final line = Paint()
      ..color = const Color(0xFF65B67C)
      ..strokeWidth = 2
      ..style = PaintingStyle.stroke;
    final path = Path();
    for (var index = 0; index < usable.length; index++) {
      final point = usable[index];
      final x = (point.elapsedRatio!.toDouble().clamp(0, 1)) * size.width;
      final y =
          size.height -
          (point.audienceWatchRatio!.toDouble().clamp(0, 2) / 2) * size.height;
      if (index == 0) {
        path.moveTo(x, y);
      } else {
        path.lineTo(x, y);
      }
    }
    canvas.drawPath(path, line);
  }

  @override
  bool shouldRepaint(covariant _RetentionPainter oldDelegate) =>
      oldDelegate.points != points;
}
