import 'dart:io';

import 'package:flutter/material.dart';
import 'package:media_kit/media_kit.dart';
import 'package:media_kit_video/media_kit_video.dart';
import 'package:provider/provider.dart';

import '../../models/models.dart';
import '../../state/app_state.dart';
import '../widgets/common.dart';

/// VIDEO REVIEW — the content review center ("which videos could I post?").
///
/// Rows come straight from the engine's `reviewhub.list` aggregation of EXISTING
/// records (renders, review decisions, compliance, publish index). Statuses are
/// never invented here. The player is real (media_kit / libmpv); approve /
/// reject persist through `reviewhub.decide` so the engine keeps them.
class VideoReviewPage extends StatefulWidget {
  const VideoReviewPage({super.key});

  @override
  State<VideoReviewPage> createState() => _VideoReviewPageState();
}

class _VideoReviewPageState extends State<VideoReviewPage> {
  String _filter = 'all';

  static const _filters = <String, String>{
    'all': 'All',
    'ready_review': 'Ready for review',
    'approved': 'Approved',
    'rejected': 'Rejected',
    'needs_revision': 'Needs revision',
    'failed': 'Failed',
    'published': 'Published',
  };

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      context.read<AppState>().loadReviewHub();
    });
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final items = state.reviewHub;
    final shown = _filter == 'all'
        ? items
        : items.where((i) => i.status == _filter).toList();

    return Scaffold(
      appBar: AppBar(
        title: const Text('Video Review'),
        actions: [
          IconButton(
            tooltip: 'Refresh',
            onPressed: state.loadingReviewHub ? null : () => state.loadReviewHub(),
            icon: const Icon(Icons.refresh),
          ),
          const SizedBox(width: 8),
        ],
      ),
      body: Column(
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 12, 16, 4),
            child: Wrap(
              spacing: 8,
              children: [
                for (final entry in _filters.entries)
                  FilterChip(
                    label: Text(
                        '${entry.value}'
                        '${entry.key == 'all' ? '' : ' (${_count(items, entry.key)})'}'),
                    selected: _filter == entry.key,
                    onSelected: (_) => setState(() => _filter = entry.key),
                  ),
              ],
            ),
          ),
          Divider(height: 1),
          Expanded(
            child: shown.isEmpty
                ? const EmptyState(
                    icon: Icons.video_collection_outlined,
                    title: 'No videos here yet',
                    message:
                        'Rendered clips land here automatically after the AI '
                        'Auto Clipper produces them. Start there.',
                  )
                : ListView.builder(
                    padding: const EdgeInsets.all(16),
                    itemCount: shown.length,
                    itemBuilder: (context, index) =>
                        _ClipCard(item: shown[index]),
                  ),
          ),
        ],
      ),
    );
  }

  int _count(List<ReviewHubItem> items, String status) =>
      items.where((i) => i.status == status).length;
}

/// Vertical thumbnail of one rendered clip, loaded once per card.
class _ClipThumb extends StatefulWidget {
  const _ClipThumb({required this.filePath});

  final String filePath;

  @override
  State<_ClipThumb> createState() => _ClipThumbState();
}

class _ClipThumbState extends State<_ClipThumb> {
  Future<MediaThumbnail?>? _load;

  @override
  void initState() {
    super.initState();
    _load = _fetch();
  }

  @override
  void didUpdateWidget(_ClipThumb oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.filePath != widget.filePath) _load = _fetch();
  }

  Future<MediaThumbnail?>? _fetch() {
    if (widget.filePath.isEmpty) return Future.value(null);
    return context
        .read<AppState>()
        .loadThumbnail(widget.filePath, atS: 1.5, width: 180);
  }

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return ClipRRect(
      borderRadius: BorderRadius.circular(8),
      child: SizedBox(
        width: 54,
        height: 84,
        child: FutureBuilder<MediaThumbnail?>(
          future: _load,
          builder: (context, snapshot) {
            final path = snapshot.data?.path ?? '';
            if (path.isNotEmpty && File(path).existsSync()) {
              return Image.file(
                File(path),
                width: 54,
                height: 84,
                fit: BoxFit.cover,
                // A corrupt thumbnail must not break the list.
                errorBuilder: (context, error, stack) => Container(
                  color: scheme.surfaceContainerHighest,
                  child: Icon(Icons.videocam, color: scheme.outline),
                ),
              );
            }
            return Container(
              color: scheme.surfaceContainerHighest,
              child: Icon(Icons.videocam, color: scheme.outline),
            );
          },
        ),
      ),
    );
  }
}

/// Five representative timestamps across a rendered clip.
///
/// The ends are deliberately avoided: the first frame is often black and the
/// final frame can be a transition. Short renders still get distinct interior
/// samples, and an unknown duration yields no frames rather than a fake one.
List<double> reviewFrameTimes(double durationS, {int count = 5}) {
  if (!durationS.isFinite || durationS <= 0 || count < 1) return const [];
  final last = durationS > 0.2 ? durationS - 0.1 : durationS;
  final times = <double>[];
  for (var index = 0; index < count; index++) {
    final ratio = (index + 1) / (count + 1);
    final at = double.parse((last * ratio).toStringAsFixed(3));
    if (!times.contains(at)) times.add(at);
  }
  return times;
}

/// Real frames sampled across the render, shown before a reviewer decides.
class _ReviewFrameStrip extends StatefulWidget {
  const _ReviewFrameStrip({required this.filePath, required this.durationS});

  final String filePath;
  final double durationS;

  @override
  State<_ReviewFrameStrip> createState() => _ReviewFrameStripState();
}

class _ReviewFrameStripState extends State<_ReviewFrameStrip> {
  Future<List<MediaThumbnail?>>? _load;

  @override
  void initState() {
    super.initState();
    _load = _fetch();
  }

  @override
  void didUpdateWidget(_ReviewFrameStrip oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.filePath != widget.filePath ||
        oldWidget.durationS != widget.durationS) {
      _load = _fetch();
    }
  }

  Future<List<MediaThumbnail?>> _fetch() {
    final times = reviewFrameTimes(widget.durationS);
    if (widget.filePath.isEmpty || times.isEmpty) {
      return Future.value(const <MediaThumbnail?>[]);
    }
    final state = context.read<AppState>();
    return Future.wait(times.map((at) => state.loadThumbnail(
          widget.filePath,
          atS: at,
          width: 360,
        )));
  }

  Widget _frameImage(MediaThumbnail? thumbnail, ColorScheme scheme) {
    final path = thumbnail?.path ?? '';
    if (path.isNotEmpty && File(path).existsSync()) {
      return Image.file(
        File(path),
        width: double.infinity,
        fit: BoxFit.cover,
        errorBuilder: (context, error, stack) => Container(
          color: scheme.surfaceContainerHighest,
          child: Icon(Icons.image_not_supported_outlined,
              color: scheme.outline),
        ),
      );
    }
    return Container(
      color: scheme.surfaceContainerHighest,
      child: Icon(Icons.image_not_supported_outlined, color: scheme.outline),
    );
  }

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final times = reviewFrameTimes(widget.durationS);
    return InfoCard(
      title: 'Representative frames',
      icon: Icons.photo_library_outlined,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'Sampled across this render. Check faces, subject framing and '
            'captions before approving.',
            style: Theme.of(context).textTheme.bodySmall,
          ),
          const SizedBox(height: 8),
          SizedBox(
            height: 132,
            child: FutureBuilder<List<MediaThumbnail?>>(
              future: _load,
              builder: (context, snapshot) {
                if (snapshot.connectionState != ConnectionState.done) {
                  return const Center(child: CircularProgressIndicator());
                }
                final frames = snapshot.data ?? const <MediaThumbnail?>[];
                if (snapshot.hasError || frames.isEmpty) {
                  return Center(
                    child: Text(
                      'Frame previews unavailable. Play the render before '
                      'deciding.',
                      textAlign: TextAlign.center,
                      style: Theme.of(context).textTheme.bodySmall,
                    ),
                  );
                }
                return Row(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    for (var index = 0; index < times.length; index++)
                      Expanded(
                        child: Padding(
                          padding: EdgeInsets.only(
                              right: index == times.length - 1 ? 0 : 6),
                          child: Column(
                            children: [
                              Expanded(
                                child: ClipRRect(
                                  borderRadius: BorderRadius.circular(6),
                                  child: _frameImage(
                                    index < frames.length ? frames[index] : null,
                                    scheme,
                                  ),
                                ),
                              ),
                              const SizedBox(height: 3),
                              Text(_mmss(times[index]),
                                  style:
                                      Theme.of(context).textTheme.labelSmall),
                            ],
                          ),
                        ),
                      ),
                  ],
                );
              },
            ),
          ),
        ],
      ),
    );
  }
}

class _ClipCard extends StatelessWidget {
  const _ClipCard({required this.item});

  final ReviewHubItem item;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final score = item.score;
    return Card(
      clipBehavior: Clip.antiAlias,
      margin: const EdgeInsets.only(bottom: 10),
      child: InkWell(
        onTap: () => _openDetail(context),
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Row(
            children: [
              // A real frame from the rendered clip, so triage does not
              // require opening the file. Falls back to the icon (never a
              // fake image) when the engine cannot produce one.
              _ClipThumb(filePath: item.filePath),

              const SizedBox(width: 14),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Expanded(
                          child: Text(
                            item.clipPreview.isEmpty
                                ? item.projectName
                                : item.clipPreview,
                            overflow: TextOverflow.ellipsis,
                            maxLines: 1,
                            style: Theme.of(context)
                                .textTheme
                                .titleSmall
                                ?.copyWith(fontWeight: FontWeight.w600),
                          ),
                        ),
                        if (score != null) _ScoreBadge(score: score),
                      ],
                    ),
                    const SizedBox(height: 4),
                    Text(
                      '${item.projectName} · ${item.durationLabel} · '
                      '${item.origin == 'editor' ? 'joined edit' : 'single clip'}'
                      ' · framing: '
                      '${framingStyleLabel(item.plan['framing_style']?.toString())}',
                      style: Theme.of(context).textTheme.bodySmall,
                      overflow: TextOverflow.ellipsis,
                    ),
                    const SizedBox(height: 6),
                    Row(
                      children: [
                        _StatusChip(status: item.status),
                        if (item.complianceVerdict != null) ...[
                          const SizedBox(width: 8),
                          Text(
                            'Compliance: ${item.complianceVerdict}',
                            style: Theme.of(context).textTheme.bodySmall,
                          ),
                        ],
                        if (item.publishReady) ...[
                          const SizedBox(width: 8),
                          Icon(Icons.verified_outlined,
                              size: 14, color: scheme.primary),
                        ],
                      ],
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  void _openDetail(BuildContext context) {
    Navigator.of(context).push(MaterialPageRoute<void>(
      builder: (_) => _ClipDetailPage(item: item),
    ));
  }
}

class _ScoreBadge extends StatelessWidget {
  const _ScoreBadge({required this.score});

  final double score;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final good = score >= 80;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      decoration: BoxDecoration(
        color: good
            ? scheme.primaryContainer
            : scheme.tertiaryContainer,
        borderRadius: BorderRadius.circular(12),
      ),
      child: Text(
        'AI score ${score.toStringAsFixed(0)}',
        style: TextStyle(
          fontSize: 12,
          fontWeight: FontWeight.w600,
          color: good ? scheme.onPrimaryContainer : scheme.onTertiaryContainer,
        ),
      ),
    );
  }
}

class _StatusChip extends StatelessWidget {
  const _StatusChip({required this.status});

  final String status;

  static const _labels = {
    'ready_review': ('Ready for review', Colors.orange),
    'approved': ('Approved', Color(0xFF2E7D32)),
    'rejected': ('Rejected', Colors.redAccent),
    'needs_revision': ('Needs revision', Colors.deepOrange),
    'failed': ('Failed render QC', Colors.red),
    'published': ('Published', Colors.blue),
  };

  @override
  Widget build(BuildContext context) {
    final (label, color) = _labels[status] ?? (status, Colors.grey);
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.14),
        borderRadius: BorderRadius.circular(12),
      ),
      child: Text(label,
          style: TextStyle(
              fontSize: 12, fontWeight: FontWeight.w600, color: color)),
    );
  }
}

// ---------------------------------------------------------------------------
// Detail: real playback + details + actions.
// ---------------------------------------------------------------------------

class _ClipDetailPage extends StatefulWidget {
  const _ClipDetailPage({required this.item});

  final ReviewHubItem item;

  @override
  State<_ClipDetailPage> createState() => _ClipDetailPageState();
}

class _ClipDetailPageState extends State<_ClipDetailPage> {
  /// Exactly one libmpv instance exists at a time.
  ///
  /// Opening a second clip creates a new detail page while the previous one is
  /// still being popped, so two players (and two native video textures) lived
  /// at once. On Windows that teardown races and can take the whole app down —
  /// the second clip you tapped simply closed the window. Disposing the old
  /// player before creating the new one removes the race.
  static Player? _activePlayer;

  Player? _player;
  VideoController? _controller;

  @override
  void initState() {
    super.initState();
    _open();
  }

  void _open() {
    final path = widget.item.filePath;
    if (path.isEmpty || !File(path).existsSync()) {
      return; // details still shown; player shows its honest placeholder
    }
    final previous = _activePlayer;
    if (previous != null) {
      _activePlayer = null;
      previous.dispose();
    }
    final player = Player();
    _activePlayer = player;
    _player = player;
    _controller = VideoController(player);
    player.open(Media(path));
  }

  @override
  void dispose() {
    final player = _player;
    if (player != null) {
      if (identical(_activePlayer, player)) _activePlayer = null;
      player.dispose();
    }
    super.dispose();
  }

  Future<void> _decide(String decision) async {
    final state = context.read<AppState>();
    bool saved;
    if (decision == 'rejected') {
      final note = await _askNote('Reason for rejecting (optional)');
      if (note == null || !mounted) return; // user backed out
      saved = await state.decideReviewHub(widget.item, decision, note: note);
    } else {
      saved = await state.decideReviewHub(widget.item, decision);
    }
    // Stay on the page when the engine refused the decision: popping would
    // hide the error and leave the old status on screen as if it worked.
    if (saved && mounted) Navigator.pop(context);
  }

  Future<String?> _askNote(String title) {
    final controller = TextEditingController();
    return showDialog<String>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text(title),
        content: TextField(controller: controller, autofocus: true,
            decoration: const InputDecoration(hintText: 'optional note')),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(dialogContext, null),
              child: const Text('Cancel')),
          FilledButton(
              onPressed: () => Navigator.pop(dialogContext,
                  controller.text.trim()),
              child: const Text('Reject clip')),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    // The hub may have been refreshed by a decision made from THIS item.
    final fresh = state.reviewHub
        .where((i) => i.renderId == widget.item.renderId)
        .toList();
    final item = fresh.isNotEmpty ? fresh.first : widget.item;
    final scheme = Theme.of(context).colorScheme;
    final file = File(item.filePath);
    final fileExists = item.filePath.isNotEmpty && file.existsSync();
    final clip = item.clip;
    final startS = (clip['start'] as num?)?.toDouble();
    final endS = (clip['end'] as num?)?.toDouble();
    final qc = item.qc;
    final edit = (item.plan['edit'] as Map?) ?? const {};
    final framingStyle = item.plan['framing_style']?.toString() ?? '';
    final reframeMode = item.plan['reframe_mode']?.toString() ?? '';
    final fallbackReason =
        (item.plan['fallback_reason'] ?? item.plan['fallback']?['reason'])
                ?.toString() ??
            '';
    final cuts = (edit['cuts'] as num?)?.toInt() ?? 0;
    final removed = (edit['removed_s'] as num?)?.toDouble() ?? 0;
    final editSummary = cuts > 0
        ? '$cuts pause/filler cut(s), ${removed.toStringAsFixed(1)}s removed'
        : 'continuous take (no cuts needed)';
    final qcIssues = ((qc['issues'] as List?) ?? const [])
        .whereType<Map>()
        .map((i) => Map<String, dynamic>.from(i))
        .toList();

    return Scaffold(
      appBar: AppBar(title: const Text('Clip details')),
      body: Center(
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 1000),
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              // ---------------- left: player (vertical when the render is 9:16)
              Expanded(
                flex: 5,
                child: Padding(
                  padding: const EdgeInsets.all(20),
                  child: Column(
                    children: [
                      Expanded(
                        child: Center(
                          child: fileExists && _controller != null
                              ? Video(controller: _controller!)
                              : Container(
                                  padding: const EdgeInsets.all(24),
                                  decoration: BoxDecoration(
                                    color: scheme.surfaceContainerHighest,
                                    borderRadius: BorderRadius.circular(12),
                                  ),
                                  child: Column(
                                    mainAxisSize: MainAxisSize.min,
                                    children: [
                                      Icon(Icons.videocam_off,
                                          size: 40, color: scheme.outline),
                                      const SizedBox(height: 12),
                                      Text(
                                        item.filePath.isEmpty
                                            ? 'No output file recorded.'
                                            : 'File not found at:\n${item.filePath}',
                                        textAlign: TextAlign.center,
                                        style:
                                            Theme.of(context).textTheme.bodySmall,
                                      ),
                                    ],
                                  ),
                                ),
                        ),
                      ),
                      if (fileExists && _controller != null)
                        Padding(
                          padding: const EdgeInsets.only(top: 8),
                          child: Text(
                            'Play / pause and seek with the player controls. '
                            'FullScreen and volume are built in.',
                            style: Theme.of(context).textTheme.bodySmall,
                          ),
                        ),
                    ],
                  ),
                ),
              ),
              const VerticalDivider(width: 1),
              // ---------------- right: details + actions
              Expanded(
                flex: 5,
                child: SingleChildScrollView(
                  padding: const EdgeInsets.all(20),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      _StatusChip(status: item.status),
                      const SizedBox(height: 16),
                      if (item.score != null) ...[
                        Text('AI score: ${item.score!.toStringAsFixed(0)}/100',
                            style: Theme.of(context)
                                .textTheme
                                .titleMedium
                                ?.copyWith(fontWeight: FontWeight.w700)),
                        const SizedBox(height: 4),
                        Wrap(
                          spacing: 12,
                          children: [
                            for (final component in item.scoreComponents.entries)
                              Text('${component.key}: ${component.value}',
                                  style: Theme.of(context).textTheme.bodySmall),
                          ],
                        ),
                        const SizedBox(height: 4),
                        Text(
                          'Heuristic rating of highlight quality for social '
                          'media — not a virality guarantee.',
                          style: Theme.of(context).textTheme.bodySmall,
                        ),
                        const SizedBox(height: 16),
                      ],
                      if (fileExists && item.renderDurationS > 0) ...[
                        _ReviewFrameStrip(
                          filePath: item.filePath,
                          durationS: item.renderDurationS,
                        ),
                        const SizedBox(height: 16),
                      ],
                      if (item.clipPreview.isNotEmpty) ...[
                        Text('Transcript context',
                            style: Theme.of(context).textTheme.labelLarge),
                        const SizedBox(height: 6),
                        Container(
                          padding: const EdgeInsets.all(10),
                          decoration: BoxDecoration(
                            color: scheme.surfaceContainerHighest,
                            borderRadius: BorderRadius.circular(8),
                          ),
                          child: Text(item.clipPreview,
                              style: Theme.of(context).textTheme.bodySmall),
                        ),
                        const SizedBox(height: 16),
                      ],
                      InfoCard(
                        title: 'Video details',
                        icon: Icons.info_outline,
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text('Project: ${item.projectName}'),
                            if (item.durationLabel != '—')
                              Text('Duration: ${item.durationLabel}'),
                            if (startS != null && endS != null)
                              Text('Source window: ${_mmss(startS)} → ${_mmss(endS)}'),
                            Text('File: ${item.filePath}',
                                overflow: TextOverflow.ellipsis),
                            if (qc.entries.isNotEmpty)
                              Text('Quality control: '
                                  '${qc.entries.map((e) => "${e.key}: ${e.value}").join(" · ")}',
                                  overflow: TextOverflow.ellipsis),
                            if (editSummary.isNotEmpty)
                              Text('Edit: $editSummary'),
                            if (framingStyle.isNotEmpty || reframeMode.isNotEmpty)
                              Text(
                                  'Framing: ${framingStyleLabel(framingStyle)}'
                                  '${reframeMode.isEmpty ? '' : ' → ${reframeModeLabel(reframeMode)}'}'),
                            if (fallbackReason.isNotEmpty)
                              Text('Crop rejected by QC: $fallbackReason',
                                  style: TextStyle(color: scheme.error)),
                            if (item.complianceVerdict != null)
                              Text(
                                  'Compliance: ${item.complianceVerdict}'
                                  '${item.publishReady ? ' (publish-ready)' : ''}'),
                            if (item.published != null)
                              for (final line
                                  in _publicationLines(item.published!))
                                Text(line),
                            if (item.reviewVerdict != null &&
                                item.status != item.reviewVerdict)
                              Text('Recorded review: ${item.reviewVerdict}'),
                            for (final issue in qcIssues)
                              Text(
                                '! ${issue['check'] ?? 'qc'}: '
                                '${issue['detail'] ?? ''}',
                                style: TextStyle(color: scheme.error),
                              ),
                          ],
                        ),
                      ),
                      const SizedBox(height: 16),
                      // ---------------- actions
                      Wrap(
                        spacing: 10,
                        runSpacing: 10,
                        children: [
                          FilledButton.icon(
                            onPressed: item.status == 'approved'
                                ? null
                                : () => _decide('approved'),
                            icon: const Icon(Icons.read_more),
                            label: const Text('Approve'),
                          ),
                          OutlinedButton.icon(
                            onPressed: item.status == 'rejected'
                                ? null
                                : () => _decide('rejected'),
                            icon: const Icon(Icons.do_not_disturb_on_outlined),
                            label: const Text('Reject'),
                          ),
                          OutlinedButton.icon(
                            onPressed: item.status == 'needs_revision'
                                ? null
                                : () => _decide('needs_revision'),
                            icon: const Icon(Icons.edit_note),
                            label: const Text('Needs revision'),
                          ),
                          if (item.status != 'ready_review' &&
                              item.status != 'failed')
                            OutlinedButton(
                                onPressed: () => _decide('ready_review'),
                                child: const Text('Reset to review')),
                        ],
                      ),
                      const SizedBox(height: 10),
                      Wrap(
                        spacing: 10,
                        runSpacing: 10,
                        children: [
                          OutlinedButton.icon(
                            onPressed: fileExists
                                ? () => state.openRenderFolder(item)
                                : null,
                            icon: const Icon(Icons.folder_open),
                            label: const Text('Open output folder'),
                          ),
                          if (item.publishReady && item.status == 'approved')
                            FilledButton.tonalIcon(
                              onPressed: () => context
                                  .read<AppState>()
                                  .setNotice(
                                      'Publishing is handled on the Publishing '
                                      'page (YouTube upload — always confirmed '
                                      'by a human unless automatic posting was '
                                      'explicitly enrolled).'),
                              icon: const Icon(Icons.upload_outlined),
                              label: const Text('Ready to publish'),
                            ),
                        ],
                      ),
                      const SizedBox(height: 12),
                      Text(
                        'Rejected clips are kept on disk and recoverable — '
                        'nothing here deletes your rendered videos.',
                        style: Theme.of(context).textTheme.bodySmall,
                      ),
                    ],
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// Publication state as the user needs to read it.
///
/// The engine's ledger is the only source: `PROCESSING` is NOT published, and
/// a `FAILED` upload says so with its reason instead of pretending nothing
/// happened. An empty list means nothing was ever sent.
List<String> _publicationLines(Map<String, dynamic> published) {
  final state = (published['state'] ?? '').toString();
  final videoId = published['video_id']?.toString();
  final channel = published['channel_title']?.toString();
  final error = published['error']?.toString();
  switch (state) {
    case 'PUBLISHED':
      return [
        'Published${channel != null && channel.isNotEmpty ? ' to $channel' : ''}'
            '${published['published_at'] != null ? ' · ${published['published_at']}' : ''}',
        if (videoId != null) 'YouTube video: https://youtu.be/$videoId',
      ];
    case 'UPLOADED':
    case 'PROCESSING':
      return [
        'Uploaded to YouTube, still processing — not published yet',
        if (videoId != null) 'YouTube video: https://youtu.be/$videoId',
      ];
    case 'UPLOADING':
      return const ['Upload in progress — nothing confirmed yet'];
    case 'FAILED':
      return [
        'Publish failed${error == null ? '' : ': $error'}',
      ];
    case 'RETRYING':
      return [
        'Upload was interrupted${error == null ? '' : ': $error'}',
      ];
    case 'QUEUED':
      return const ['Queued for upload'];
    default:
      return [if (state.isNotEmpty) 'Publication: $state'];
  }
}

String _mmss(double seconds) {
  final m = seconds ~/ 60;
  final s = (seconds % 60).round();
  return '${m.toString().padLeft(2, '0')}:${s.toString().padLeft(2, '0')}';
}
