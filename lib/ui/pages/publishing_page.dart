import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';

import '../../models/models.dart';
import '../../state/app_state.dart';
import '../widgets/common.dart';

/// Publishing (Phase 8): connect a YouTube grant, browse completed renders,
/// queue uploads, and watch progress.
///
/// The connection state comes straight from the engine (`youtube.status`).
/// Only a real token refresh reports `connected`; a grant that decrypts but
/// was never verified is `unknown` and the page refuses to publish until the
/// engine accepts it.
class PublishingPage extends StatefulWidget {
  const PublishingPage({super.key});

  @override
  State<PublishingPage> createState() => _PublishingPageState();
}

class _PublishingPageState extends State<PublishingPage> {
  String? _selectedProjectId;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final state = context.read<AppState>();
      state.refreshYouTubeStatus();
      state.refreshProjects();
      state.refreshAutopost();
    });
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final status = state.youTubeStatusOrNone;
    final projects = state.projects.where((p) => !p.isCorrupt).toList();
    final selected =
        _selectedProjectId ?? (projects.isNotEmpty ? projects.first.id : null);

    return Scaffold(
      appBar: AppBar(
        title: const Text('Publishing'),
        actions: [
          IconButton(
            tooltip: 'Refresh',
            onPressed: state.refreshYouTubeStatus,
            icon: const Icon(Icons.refresh),
          ),
          const SizedBox(width: 8),
        ],
      ),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          _ConnectionCard(status: status),
          const SizedBox(height: 16),
          const _AutopostCard(),
          const SizedBox(height: 16),
          if (status.connected) ...[
            _RenderPicker(projectId: selected),
            const SizedBox(height: 16),
            _PublicationsCard(projectId: selected),
            const SizedBox(height: 16),
            _PublishQueueCard(selectedProjectId: selected),
          ] else
            // EmptyState centers itself when it has room, so give it a
            // bounded slice of the page inside this scrolling ListView.
            SizedBox(
              height: 420,
              child: EmptyState(
                icon: Icons.link_off_outlined,
                title: 'Not connected',
              message: status.detail.isEmpty
                  ? 'Connect a Google account to publish renders as videos. '
                      'The OAuth grant is stored encrypted with Windows DPAPI '
                      'on this machine only - it is never sent anywhere but '
                      'Google, and never shown as plaintext.'
                  : status.detail,
              ),
            ),
        ],
      ),
    );
  }
}

class _ConnectionCard extends StatelessWidget {
  const _ConnectionCard({required this.status});

  final YouTubeStatus status;

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final style = Theme.of(context).textTheme.bodySmall;

    return InfoCard(
      title: status.statusLabel,
      icon: status.statusIcon,
      actions: [
        if (!status.configured)
          OutlinedButton.icon(
            key: const Key('youtubeClientButton'),
            onPressed: () => _editClient(context),
            icon: const Icon(Icons.key_outlined, size: 18),
            label: const Text('Add client'),
          )
        else if (!status.connected)
          FilledButton(
            key: const Key('connectYouTubeButton'),
            onPressed:
                state.connectingYouTube ? null : () => state.connectYouTube(),
            child: state.connectingYouTube
                ? const SizedBox(
                    width: 14,
                    height: 14,
                    child: CircularProgressIndicator(strokeWidth: 2),
                  )
                : const Text('Connect'),
          )
        else
          OutlinedButton(
            onPressed: () => state.disconnectYouTube(),
            child: const Text('Disconnect'),
          ),
      ],
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            status.detail.isEmpty
                ? (status.hasGrant
                    ? 'Grant stored locally; publishing unlocks once the '
                        'engine verifies the token.'
                    : 'No grant stored yet.')
                : status.detail,
            style: style,
          ),
          if (status.configured && status.channelTitle != null &&
              status.channelTitle!.isNotEmpty) ...[
            const SizedBox(height: 4),
            Text('Channel: ${status.channelTitle}', style: style),
          ],

          if (status.scope.isNotEmpty) ...[
            const SizedBox(height: 4),
            Text(
              'Scope: ${status.scope}',
              style: style?.copyWith(
                fontFamily: 'monospace',
                fontSize: 11,
              ),
            ),
          ],
        ],
      ),
    );
  }

  /// Register the user's own Google desktop OAuth client.
  Future<void> _editClient(BuildContext context) async {
    final idController = TextEditingController();
    final secretController = TextEditingController();
    final ok = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: const Text('YouTube OAuth client'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              'NoClip does not ship a client secret. Create a Google '
              '"Desktop app" OAuth client in Google Cloud Console, add '
              'http://127.0.0.1 as an authorised redirect, and paste the '
              'values here. They are stored with Windows DPAPI on this '
              'machine only.',
              style: Theme.of(dialogContext).textTheme.bodySmall,
            ),
            const SizedBox(height: 12),
            TextField(
              key: const Key('youtubeClientIdField'),
              controller: idController,
              decoration: const InputDecoration(
                  labelText: 'Client ID',
                  hintText: '…apps.googleusercontent.com'),
            ),
            const SizedBox(height: 10),
            TextField(
              key: const Key('youtubeClientSecretField'),
              controller: secretController,
              obscureText: true,
              decoration: const InputDecoration(labelText: 'Client secret'),
            ),
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(false),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () => Navigator.of(dialogContext).pop(true),
            child: const Text('Save'),
          ),
        ],
      ),
    );
    if (ok != true || !context.mounted) return;
    if (idController.text.trim().isEmpty ||
        secretController.text.trim().isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(const SnackBar(
          content: Text('Both the client ID and secret are required.')));
      return;
    }
    final error = await context
        .read<AppState>()
        .setYouTubeClient(idController.text, secretController.text);
    if (!context.mounted) return;
    ScaffoldMessenger.of(context)
        .showSnackBar(SnackBar(content: Text(error ?? 'Client saved.')));
  }
}

class _RenderPicker extends StatefulWidget {
  const _RenderPicker({required this.projectId});

  final String? projectId;

  @override
  State<_RenderPicker> createState() => _RenderPickerState();
}

class _RenderPickerState extends State<_RenderPicker> {
  String? _renderId;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final id = widget.projectId;
      if (id != null) {
        context.read<AppState>().loadPublishRenders(id);
      }
    });
  }

  @override
  void didUpdateWidget(covariant _RenderPicker oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.projectId != widget.projectId) {
      setState(() => _renderId = null);
      final id = widget.projectId;
      if (id != null) {
        context.read<AppState>().loadPublishRenders(id);
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final renders =
        state.publishRenders[widget.projectId] ?? const <RenderRecord>[];
    final canPublish = _renderId != null && widget.projectId != null;

    return InfoCard(
      title: 'Publish a render',
      icon: Icons.movie_filter_outlined,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (widget.projectId == null)
            Text(
              'Add a project first - uploads always belong to a project.',
              style: Theme.of(context).textTheme.bodySmall,
            )
          else if (renders.isEmpty)
            Text(
              'This project has no completed renders yet. Render one on the '
              'project page, then come back.',
              style: Theme.of(context).textTheme.bodySmall,
            )
          else ...[
            DropdownButtonFormField<String>(
              key: const Key('publishRenderDropdown'),
              initialValue: _renderId,
              decoration: const InputDecoration(
                labelText: 'Completed render',
                border: OutlineInputBorder(),
              ),
              items: [
                for (final r in renders)
                  DropdownMenuItem(
                    value: r.id,
                    child: Text('${r.id} (${r.sizeLabel})'),
                  ),
              ],
              onChanged: (id) => setState(() => _renderId = id),
            ),
            const SizedBox(height: 12),
            FilledButton.icon(
              key: const Key('publishStartButton'),
              onPressed: canPublish
                  ? () => _startPublish(context.read<AppState>())
                  : null,
              icon: const Icon(Icons.video_library_outlined),
              label: const Text('Publish to YouTube'),
            ),
          ],
        ],
      ),
    );
  }

  Future<void> _startPublish(AppState state) async {
    final projectId = widget.projectId;
    final renderId = _renderId;
    if (projectId == null || renderId == null) return;
    final match =
        state.publishRenders[projectId]?.where((r) => r.id == renderId);
    if (match == null || match.isEmpty) return;
    final render = match.first;

    // Thumbnail choices come from the project's own asset registry.
    if (!state.assets.containsKey(projectId)) {
      await state.loadAssets(projectId);
    }
    if (!mounted) return;
    final images = (state.assets[projectId] ?? const <CreatorAsset>[])
        .where((a) => a.type == 'image' || a.type == 'thumbnail')
        .where((a) => a.status != 'missing')
        .toList();

    final result = await showDialog<_PublishDialogResult>(
      context: context,
      builder: (_) => _MetadataDialog(
        suggestedTitle: 'My video - ${render.id}',
        assets: images,
      ),
    );
    if (!mounted || result == null) return;

    final error = await state.publishToYouTube(
      projectId,
      renderId: render.id,
      metadata: result.metadata.toRpc(),
      thumbnailAssetId: result.thumbnailAssetId,
      confirmUnapproved: result.confirmUnapproved,
    );
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(error == null
            ? 'Upload job started.'
            : 'Publish failed: $error'),
      ),
    );
    if (error == null) {
      setState(() => _renderId = null);
    }
  }
}

class _PublishQueueCard extends StatelessWidget {
  const _PublishQueueCard({required this.selectedProjectId});

  final String? selectedProjectId;

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final jobs = state.jobs.values
        .where((j) =>
            j.type == 'youtube_publish' &&
            (selectedProjectId == null || j.projectId == selectedProjectId))
        .toList();

    return InfoCard(
      title: 'Publish queue',
      icon: Icons.playlist_add_check_outlined,
      child: jobs.isEmpty
          ? Text(
              'No upload jobs yet. Pick a completed render above and publish '
              'it - the upload runs in the engine as a cancelable job with '
              'resume-on-error.',
              style: Theme.of(context).textTheme.bodySmall,
            )
          : Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [for (final job in jobs) _JobRow(job: job)],
            ),
    );
  }
}

class _JobRow extends StatelessWidget {
  const _JobRow({required this.job});

  final JobInfo job;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final active = job.isActive;
    final failed = job.isTerminal && !active && job.progressPct < 100;
    final icon = failed
        ? Icons.error_outline
        : (active ? Icons.autorenew : Icons.check_circle_outline);
    final color =
        failed ? scheme.error : (active ? scheme.primary : scheme.secondary);

    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        children: [
          Icon(icon, size: 18, color: color),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              '${job.type} • ${job.status} • '
              '${job.progressPct.toStringAsFixed(0)}% • ${job.message}',
              style: Theme.of(context).textTheme.bodySmall,
            ),
          ),
        ],
      ),
    );
  }
}

/// Phase 9: automatic posting. The engine ships OFF in safe mode; this card
/// only reads and writes engine state — the interlocks live server-side.
class _AutopostCard extends StatelessWidget {
  const _AutopostCard();

  static const _modeLabels = {
    'safe': 'Safe — evaluate only, never publish',
    'semi': 'Semi-automatic — publish after per-batch confirmation',
    'full': 'Full automation — publish eligible candidates unattended',
  };

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final status = state.autopost;
    if (status == null) {
      return InfoCard(
        title: 'Automatic posting',
        icon: Icons.auto_awesome_outlined,
        child: state.loadingAutopost
            ? const LinearProgressIndicator(minHeight: 2)
            : Text(
                'Status unavailable.',
                style: Theme.of(context).textTheme.bodySmall,
              ),
      );
    }
    final config = status.config;

    return InfoCard(
      title: 'Automatic posting',
      icon: Icons.auto_awesome_outlined,
      actions: [
        Switch(
          key: const Key('autopostToggle'),
          value: config.enabled,
          onChanged: (on) => _setEnabled(context, on),
        ),
      ],
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            config.enabled
                ? _modeLabels[config.mode] ?? config.mode
                : 'OFF — nothing is ever uploaded without you. Turn on to '
                    'evaluate enrolled projects against the publish rules.',
            style: Theme.of(context).textTheme.bodySmall,
          ),
          const SizedBox(height: 12),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              SegmentedButton<String>(
                key: const Key('autopostModeSelector'),
                segments: const [
                  ButtonSegment(value: 'safe', label: Text('Safe')),
                  ButtonSegment(value: 'semi', label: Text('Semi')),
                  ButtonSegment(value: 'full', label: Text('Full')),
                ],
                selected: {config.mode},
                onSelectionChanged: config.enabled
                    ? (selection) => _setMode(context, selection.first)
                    : null,
              ),
              Text(
                'Max ${config.maxPostsPerDay}/day • '
                '≥${config.minIntervalMinutes} min apart • '
                '≤${config.maxRetriesPerCandidate} retries',
                style: Theme.of(context).textTheme.bodySmall,
              ),
              IconButton(
                tooltip: 'Edit limits',
                onPressed: () => _editLimits(context, config),
                icon: const Icon(Icons.tune, size: 20),
              ),
              OutlinedButton(
                key: const Key('autopostRunButton'),
                onPressed: () => state.runAutopost(),
                child: const Text('Run pass'),
              ),
            ],
          ),
          const SizedBox(height: 12),
          if (status.candidates.isEmpty)
            Text(
              'No projects enrolled. Open a project and enroll its latest '
              'completed render from the project page.',
              style: Theme.of(context).textTheme.bodySmall,
            )
          else
            for (final candidate in status.candidates)
              _AutopostCandidateRow(
                candidate: candidate,
                canConfirm: config.enabled &&
                    config.mode == 'semi' &&
                    candidate.eligible,
              ),
        ],
      ),
    );
  }

  Future<void> _setEnabled(BuildContext context, bool on) async {
    final state = context.read<AppState>();
    final config = state.autopost?.config;
    if (on && config != null && config.mode == 'full' && !config.fullConfirmed) {
      // The engine refuses this too; do not even send it.
      if (!context.mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(const SnackBar(
          content: Text(
              'Full mode was never confirmed. Re-select it to confirm.')));
      return;
    }
    final error = await state.configureAutopost({'enabled': on});
    if (!context.mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(
        content: Text(error ??
            (on ? 'Automatic posting is ON.' : 'Automatic posting is OFF.'))));
  }

  Future<void> _setMode(BuildContext context, String mode) async {
    final state = context.read<AppState>();
    Map<String, dynamic>? updates = {'mode': mode};
    if (mode == 'full') {
      if (!context.mounted) return;
      final confirmed = await showDialog<bool>(
        context: context,
        builder: (_) => const _FullModeDialog(),
      );
      if (confirmed != true) return;
      updates = {'mode': 'full', 'confirm_full': true};
    }
    final error = await state.configureAutopost(updates);
    if (!context.mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(
        content: Text(error ?? 'Mode set to $mode.')));
  }

  Future<void> _editLimits(
      BuildContext context, AutopostConfig config) async {
    final maxPerDay = TextEditingController(
        text: config.maxPostsPerDay.toString());
    final minInterval = TextEditingController(
        text: config.minIntervalMinutes.toString());
    final retries = TextEditingController(
        text: config.maxRetriesPerCandidate.toString());
    final ok = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: const Text('Automatic posting limits'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            TextField(
              controller: maxPerDay,
              keyboardType: TextInputType.number,
              decoration: const InputDecoration(
                  labelText: 'Max posts per day (0-100)'),
            ),
            const SizedBox(height: 10),
            TextField(
              controller: minInterval,
              keyboardType: TextInputType.number,
              decoration: const InputDecoration(
                  labelText: 'Min interval between posts (minutes, 0-1440)'),
            ),
            const SizedBox(height: 10),
            TextField(
              controller: retries,
              keyboardType: TextInputType.number,
              decoration: const InputDecoration(
                  labelText: 'Max attempts per candidate (0-10)'),
            ),
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(false),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () => Navigator.of(dialogContext).pop(true),
            child: const Text('Save'),
          ),
        ],
      ),
    );
    if (ok != true) return;
    if (!context.mounted) return;
    final error = await context.read<AppState>().configureAutopost({
      'limits': {
        'max_posts_per_day': int.tryParse(maxPerDay.text.trim()) ?? -1,
        'min_interval_minutes': int.tryParse(minInterval.text.trim()) ?? -1,
        'max_retries_per_candidate': int.tryParse(retries.text.trim()) ?? -1,
      },
    });
    if (context.mounted) {
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(
          content:
              Text(error ?? 'Limits saved.')));
    }
  }
}

class _FullModeDialog extends StatelessWidget {
  const _FullModeDialog();

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: const Text('Enable full automation?'),
      content: const Text(
        'In full mode the engine uploads eligible rendered clips to YouTube '
        'without asking you again, as long as automatic posting stays ON.\n\n'
        'Every upload must still pass the same rules as a manual publish: '
        'a verified YouTube connection, a publish-ready compliance verdict, '
        'valid metadata, and the posting limits below. Blocked candidates '
        'are never retried past the cap.\n\n'
        'Do you want unattended posting?',
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.of(context).pop(false),
          child: const Text('No, keep asking me'),
        ),
        FilledButton(
          key: const Key('autopostFullConfirm'),
          onPressed: () => Navigator.of(context).pop(true),
          child: const Text('Yes, enable full automation'),
        ),
      ],
    );
  }
}

class _AutopostCandidateRow extends StatelessWidget {
  const _AutopostCandidateRow({
    required this.candidate,
    required this.canConfirm,
  });

  final AutopostCandidate candidate;
  final bool canConfirm;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final style = Theme.of(context).textTheme.bodySmall;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        children: [
          Icon(
            candidate.eligible
                ? Icons.check_circle_outline
                : Icons.block_outlined,
            size: 18,
            color: candidate.eligible ? scheme.secondary : scheme.outline,
          ),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              '${candidate.projectId} • ${candidate.renderId} — '
              '${candidate.blockerLabel}',
              style: style,
            ),
          ),
          if (canConfirm)
            TextButton(
              key: Key('autopostConfirm-${candidate.projectId}'),
              onPressed: () async {
                final error = await context
                    .read<AppState>()
                    .confirmAutopost(candidate.projectId);
                if (context.mounted) {
                  ScaffoldMessenger.of(context).showSnackBar(SnackBar(
                      content: Text(error ?? 'Publish queued.')));
                }
              },
              child: const Text('Confirm'),
            ),
        ],
      ),
    );
  }
}


// ------------------------------------------------------- publication history
/// The durable ledger for one project: what was sent, what YouTube said, and
/// what can safely be retried. This reads `publish.list`, never local guesses.
class _PublicationsCard extends StatefulWidget {
  const _PublicationsCard({required this.projectId});

  final String? projectId;

  @override
  State<_PublicationsCard> createState() => _PublicationsCardState();
}

class _PublicationsCardState extends State<_PublicationsCard> {
  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void didUpdateWidget(covariant _PublicationsCard oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.projectId != widget.projectId) _load();
  }

  void _load() {
    final id = widget.projectId;
    if (id == null) return;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) context.read<AppState>().loadPublications(id);
    });
  }

  Future<void> _run(Future<String?> Function() action) async {
    final error = await action();
    if (!mounted) return;
    if (error != null) {
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(error)));
    }
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final projectId = widget.projectId;
    final rows = projectId == null
        ? const <PublicationRecord>[]
        : state.publications[projectId] ?? const <PublicationRecord>[];
    final theme = Theme.of(context);

    return InfoCard(
      title: 'Publication history',
      icon: Icons.history_outlined,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (projectId == null)
            Text('Select a project to see its publications.',
                style: theme.textTheme.bodySmall)
          else if (rows.isEmpty)
            Text(
              'Nothing published from this project yet. An upload is recorded '
              'here before the first byte is sent.',
              style: theme.textTheme.bodySmall,
            )
          else
            for (final record in rows) ...[
              _PublicationRow(
                record: record,
                projectId: projectId,
                onPoll: () => _run(() => state.pollPublication(projectId, record)),
                onRetry: () => _run(() => state.retryPublication(projectId, record)),
                onCancel: () =>
                    _run(() => state.cancelPublication(projectId, record)),
                onThumbnail: () =>
                    _run(() => state.retryThumbnail(projectId, record)),
              ),
              if (record != rows.last) const Divider(height: 20),
            ],
        ],
      ),
    );
  }
}

class _PublicationRow extends StatelessWidget {
  const _PublicationRow({
    required this.record,
    required this.projectId,
    required this.onPoll,
    required this.onRetry,
    required this.onCancel,
    required this.onThumbnail,
  });

  final PublicationRecord record;
  final String projectId;
  final VoidCallback onPoll;
  final VoidCallback onRetry;
  final VoidCallback onCancel;
  final VoidCallback onThumbnail;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final url = record.url ?? '';
    final thumbnailLabel = switch (record.thumbnailState) {
      'uploaded' => 'Thumbnail confirmed by YouTube',
      'failed' => 'Thumbnail failed',
      'pending' => 'Thumbnail pending',
      _ => 'No custom thumbnail',
    };
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          children: [
            Chip(
              key: Key('publicationState-${record.id}'),
              label: Text(record.stateLabel),
              visualDensity: VisualDensity.compact,
              backgroundColor: record.isLive
                  ? theme.colorScheme.primaryContainer
                  : record.state == 'FAILED'
                      ? theme.colorScheme.errorContainer
                      : null,
            ),
            const SizedBox(width: 8),
            Expanded(
              child: Text(record.title,
                  style: theme.textTheme.titleSmall,
                  overflow: TextOverflow.ellipsis),
            ),
          ],
        ),
        const SizedBox(height: 4),
        Text('${record.renderId} · ${record.channelTitle ?? "channel unknown"}',
            style: theme.textTheme.bodySmall),
        if (record.state == 'UPLOADED' || record.state == 'PROCESSING')
          Padding(
            padding: const EdgeInsets.only(top: 4),
            child: Text(
              'YouTube accepted the file; it is not necessarily visible yet. '
              'Check with YouTube before calling it published.',
              style: theme.textTheme.bodySmall,
            ),
          ),
        if (record.publishAt != null)
          Padding(
            padding: const EdgeInsets.only(top: 4),
            child: Text(
              record.isScheduled
                  ? 'Scheduled for ${_localStamp(record.publishAt!)} (local time)'
                  : 'Requested publish time ${_localStamp(record.publishAt!)}',
              style: theme.textTheme.bodySmall,
            ),
          ),
        if (record.thumbnailState != 'none')
          Padding(
            padding: const EdgeInsets.only(top: 4),
            child: Text(thumbnailLabel, style: theme.textTheme.bodySmall),
          ),
        if (record.errorMessage != null)
          Padding(
            padding: const EdgeInsets.only(top: 4),
            child: Text(
              '${record.errorCode ?? "ERROR"}: ${record.errorMessage}',
              style: theme.textTheme.bodySmall
                  ?.copyWith(color: theme.colorScheme.error),
            ),
          ),
        if (url.isNotEmpty)
          Padding(
            padding: const EdgeInsets.only(top: 4),
            child: SelectableText(url, style: theme.textTheme.bodySmall),
          ),
        const SizedBox(height: 6),
        Wrap(
          spacing: 8,
          children: [
            if (record.accepted)
              TextButton(onPressed: onPoll, child: const Text('Check status')),
            if (record.accepted)
              TextButton(
                onPressed: () {
                  Clipboard.setData(ClipboardData(text: url));
                  ScaffoldMessenger.of(context).showSnackBar(
                      const SnackBar(content: Text('Link copied.')));
                },
                child: const Text('Copy link'),
              ),
            if (record.thumbnailState == 'failed' && record.accepted)
              TextButton(
                onPressed: onThumbnail,
                child: const Text('Retry thumbnail'),
              ),
            if (record.canRetry && !record.accepted && record.isLive == false)
              TextButton(
                key: Key('publicationRetry-${record.id}'),
                onPressed: onRetry,
                child: const Text('Retry publish'),
              ),
            if (record.canCancel)
              TextButton(
                onPressed: onCancel,
                child: const Text('Cancel locally'),
              ),
          ],
        ),
      ],
    );
  }
}

String _localStamp(String iso) {
  final parsed = DateTime.tryParse(iso);
  if (parsed == null) return iso;
  final local = parsed.toLocal();
  String two(int v) => v.toString().padLeft(2, '0');
  return '${local.year}-${two(local.month)}-${two(local.day)} '
      '${two(local.hour)}:${two(local.minute)}';
}

// ------------------------------------------------------------ publish dialog
class _PublishDialogResult {
  const _PublishDialogResult(this.metadata, this.thumbnailAssetId,
      this.confirmUnapproved);

  final YouTubeMetadata metadata;
  final String? thumbnailAssetId;
  final bool confirmUnapproved;
}

class _MetadataDialog extends StatefulWidget {
  const _MetadataDialog({required this.suggestedTitle, required this.assets});

  final String suggestedTitle;
  final List<CreatorAsset> assets;

  @override
  State<_MetadataDialog> createState() => _MetadataDialogState();
}

class _MetadataDialogState extends State<_MetadataDialog> {
  late final TextEditingController _title;
  final _description = TextEditingController();
  final _tags = TextEditingController();
  final _language = TextEditingController(text: 'en');
  final _playlist = TextEditingController();
  String _privacy = 'private';
  String _category = '22';
  bool _kids = false;
  bool _override = false;
  String? _thumbnailId;
  DateTime? _schedule;
  String? _error;

  static const _privacyLabels = <String, String>{
    'private': 'Private',
    'unlisted': 'Unlisted (link only)',
    'public': 'Public',
  };

  /// YouTube's category ids. 22 (People & Blogs) is preselected and visible,
  /// not hidden: the Data API marks categoryId as required on insert.
  static const _categories = <String, String>{
    '22': 'People & Blogs',
    '24': 'Entertainment',
    '27': 'Education',
    '28': 'Science & Technology',
    '20': 'Gaming',
    '10': 'Music',
    '17': 'Sports',
    '26': 'Howto & Style',
    '25': 'News & Politics',
    '23': 'Comedy',
    '1': 'Film & Animation',
    '2': 'Autos & Vehicles',
    '15': 'Pets & Animals',
    '19': 'Travel & Events',
    '29': 'Nonprofits & Activism',
  };

  @override
  void initState() {
    super.initState();
    _title = TextEditingController(text: widget.suggestedTitle);
  }

  @override
  void dispose() {
    _title.dispose();
    _description.dispose();
    _tags.dispose();
    _language.dispose();
    _playlist.dispose();
    super.dispose();
  }

  Future<void> _pickSchedule() async {
    final now = DateTime.now();
    final day = await showDatePicker(
      context: context,
      initialDate: _schedule ?? now.add(const Duration(days: 1)),
      firstDate: now,
      lastDate: now.add(const Duration(days: 365 * 2)),
      helpText: 'Scheduled publish date (local time)',
    );
    if (day == null || !mounted) return;
    final time = await showTimePicker(
      context: context,
      initialTime:
          TimeOfDay.fromDateTime(_schedule ?? now.add(const Duration(hours: 1))),
      helpText: 'Local time',
    );
    if (time == null || !mounted) return;
    setState(() {
      _schedule =
          DateTime(day.year, day.month, day.day, time.hour, time.minute);
      _privacy = 'private';
    });
  }

  void _submit() {
    final title = _title.text.trim();
    final schedule = _schedule;
    if (title.isEmpty) {
      setState(() => _error = 'A title is required.');
      return;
    }
    if (schedule != null && !schedule.isAfter(DateTime.now())) {
      setState(() => _error = 'The scheduled time must be in the future.');
      return;
    }
    Navigator.of(context).pop(
      _PublishDialogResult(
        YouTubeMetadata(
          title: title,
          description: _description.text.trim(),
          tags: _tags.text
              .split(',')
              .map((s) => s.trim())
              .where((s) => s.isNotEmpty)
              .toList(),
          privacyStatus: schedule != null ? 'private' : _privacy,
          categoryId: _category,
          madeForKids: _kids,
          defaultLanguage: _language.text.trim(),
          publishAt: schedule,
          playlistId: _playlist.text.trim(),
        ),
        _thumbnailId,
        _override,
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return AlertDialog(
      title: const Text('Upload to YouTube'),
      scrollable: true,
      content: SizedBox(
        width: 440,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            TextField(
              key: const Key('publishTitleField'),
              controller: _title,
              maxLength: 100,
              autofocus: true,
              decoration: const InputDecoration(
                labelText: 'Title (required, max 100 chars)',
                border: OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 10),
            TextField(
              controller: _description,
              maxLength: 5000,
              maxLines: 3,
              minLines: 1,
              decoration: const InputDecoration(
                labelText: 'Description (max 5000 chars)',
                border: OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 10),
            TextField(
              controller: _tags,
              decoration: const InputDecoration(
                labelText: 'Tags - comma-separated, 500 chars total',
                border: OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 10),
            DropdownButtonFormField<String>(
              key: const Key('publishCategoryDropdown'),
              initialValue: _category,
              decoration: const InputDecoration(
                labelText: 'Category (required by YouTube)',
                border: OutlineInputBorder(),
              ),
              items: [
                for (final entry in _categories.entries)
                  DropdownMenuItem(
                      value: entry.key, child: Text(entry.value)),
              ],
              onChanged: (v) => setState(() => _category = v ?? '22'),
            ),
            const SizedBox(height: 10),
            DropdownButtonFormField<String>(
              initialValue: _privacy,
              decoration: const InputDecoration(
                labelText: 'Privacy',
                border: OutlineInputBorder(),
              ),
              items: [
                for (final e in _privacyLabels.entries)
                  DropdownMenuItem(value: e.key, child: Text(e.value)),
              ],
              onChanged: (v) => setState(() => _privacy = v ?? 'private'),
            ),
            const SizedBox(height: 10),
            Row(
              children: [
                Expanded(
                  child: TextField(
                    controller: _language,
                    decoration: const InputDecoration(
                      labelText: 'Language (BCP-47, e.g. en)',
                      border: OutlineInputBorder(),
                    ),
                  ),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: TextField(
                    controller: _playlist,
                    decoration: const InputDecoration(
                      labelText: 'Playlist ID (not applied)',
                      helperText: 'Needs a broader Google scope',
                      border: OutlineInputBorder(),
                    ),
                  ),
                ),
              ],
            ),
            if (widget.assets.isNotEmpty) ...[
              const SizedBox(height: 10),
              DropdownButtonFormField<String>(
                key: const Key('publishThumbnailDropdown'),
                initialValue: _thumbnailId ?? '',
                decoration: const InputDecoration(
                  labelText: 'Custom thumbnail (optional)',
                  border: OutlineInputBorder(),
                ),
                items: [
                  const DropdownMenuItem<String>(
                      value: '', child: Text('No custom thumbnail')),
                  for (final asset in widget.assets)
                    DropdownMenuItem<String>(
                      value: asset.id,
                      child: Text(
                          '${asset.originalFilename} '
                          '(${(asset.sizeBytes / (1024 * 1024)).toStringAsFixed(1)} MB)'),
                    ),
                ],
                onChanged: (v) => setState(
                    () => _thumbnailId = (v == null || v.isEmpty) ? null : v),
              ),
            ],
            const SizedBox(height: 6),
            Row(
              children: [
                Expanded(
                  child: Text(
                    _schedule == null
                        ? 'Publishes when YouTube finishes processing.'
                        : 'Scheduled for '
                            '${_localStamp(_schedule!.toIso8601String())} '
                            'local time. Private until then.',
                    style: theme.textTheme.bodySmall,
                  ),
                ),
                TextButton(
                  key: const Key('publishScheduleButton'),
                  onPressed: _pickSchedule,
                  child: Text(_schedule == null ? 'Schedule' : 'Change'),
                ),
                if (_schedule != null)
                  IconButton(
                    tooltip: 'Clear schedule',
                    onPressed: () => setState(() => _schedule = null),
                    icon: const Icon(Icons.close),
                  ),
              ],
            ),
            CheckboxListTile(
              contentPadding: EdgeInsets.zero,
              dense: true,
              title: const Text('Made for kids'),
              subtitle: const Text('Self-declared COPPA setting'),
              value: _kids,
              onChanged: (v) => setState(() => _kids = v ?? false),
            ),
            CheckboxListTile(
              key: const Key('publishOverrideCheckbox'),
              contentPadding: EdgeInsets.zero,
              dense: true,
              title: const Text('Publish without approval'),
              subtitle: const Text(
                  'Only if this cut has not been approved in Review & Approval. '
                  'The override is recorded with the publication.'),
              value: _override,
              onChanged: (v) => setState(() => _override = v ?? false),
            ),
            if (_error != null)
              Text(_error!, style: TextStyle(color: theme.colorScheme.error)),
          ],
        ),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.of(context).pop(),
          child: const Text('Cancel'),
        ),
        FilledButton(
          key: const Key('publishConfirmButton'),
          onPressed: _submit,
          child: const Text('Publish'),
        ),
      ],
    );
  }
}
