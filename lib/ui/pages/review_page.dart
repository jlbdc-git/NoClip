import 'dart:io';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../models/models.dart';
import '../../state/app_state.dart';
import 'editor_page.dart';
import '../widgets/common.dart';

/// Review (Phase 5): the human checkpoint before anything can be published.
///
/// Nothing here approves anything automatically. The compliance verdict shown
/// here comes from the engine's compliance service (Phase 7); until a check
/// has been run it is honestly reported as "not evaluated" and the cut
/// cannot be published.
class ReviewPage extends StatefulWidget {
  const ReviewPage({super.key});

  @override
  State<ReviewPage> createState() => _ReviewPageState();
}

class _ReviewPageState extends State<ReviewPage> {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      context.read<AppState>().refreshProjects();
    });
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final projects = state.projects.where((p) => !p.isCorrupt).toList();

    return Scaffold(
      appBar: AppBar(
        title: const Text('Review'),
        actions: [
          IconButton(
            tooltip: 'Refresh',
            onPressed: () => state.refreshProjects(),
            icon: const Icon(Icons.refresh),
          ),
          const SizedBox(width: 8),
        ],
      ),
      body: projects.isEmpty
          ? const EmptyState(
              icon: Icons.fact_check_outlined,
              title: 'Nothing to review yet',
              message: 'Build a cut in the Editor and render it. The rendered '
                  'edit then appears here for a human decision.',
            )
          : ListView.builder(
              padding: const EdgeInsets.all(16),
              itemCount: projects.length,
              itemBuilder: (context, index) {
                final project = projects[index];
                final review = state.reviewFor(project.id);
                return Card(
                  child: ListTile(
                    leading: Icon(
                      review?.isApproved == true
                          ? Icons.how_to_reg
                          : Icons.fact_check_outlined,
                      color: review?.isApproved == true
                          ? Colors.green.shade600
                          : Theme.of(context).colorScheme.onSurfaceVariant,
                    ),
                    title:
                        Text(project.name, overflow: TextOverflow.ellipsis),
                    subtitle: Text(review == null
                        ? 'no cut reviewed yet'
                        : '${review.status} · compliance ${review.complianceStatus}'),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => Navigator.push(
                      context,
                      MaterialPageRoute<void>(
                        builder: (_) =>
                            ReviewWorkspacePage(projectId: project.id),
                      ),
                    ),
                  ),
                );
              },
            ),
    );
  }
}

/// The review screen for one project: the rendered result, the cut, the
/// transcript it was built from, the honest compliance state, and the
/// approve / send back / reject decision.
class ReviewWorkspacePage extends StatefulWidget {
  const ReviewWorkspacePage({super.key, required this.projectId});

  final String projectId;

  @override
  State<ReviewWorkspacePage> createState() => _ReviewWorkspacePageState();
}

class _ReviewWorkspacePageState extends State<ReviewWorkspacePage> {
  final TextEditingController _reviewer = TextEditingController();
  final TextEditingController _note = TextEditingController();
  String _previewPath = '';
  double _previewAt = 0;
  bool _busy = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _load());
  }

  @override
  void dispose() {
    _reviewer.dispose();
    _note.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    final state = context.read<AppState>();
    await Future.wait([
      state.loadEdl(widget.projectId),
      state.loadReview(widget.projectId),
      state.loadRenders(widget.projectId),
      state.loadTranscript(widget.projectId),
      state.loadCompliance(widget.projectId),
    ]);
    await _grabPreview();
  }

  /// Pull two REAL frames out of the rendered edit with FFmpeg.
  Future<void> _grabPreview() async {
    if (!mounted) return;
    final state = context.read<AppState>();
    final renders = (state.renders[widget.projectId] ?? const <RenderRecord>[])
        .where((r) => r.fromEditor && r.path.isNotEmpty)
        .toList();
    if (renders.isEmpty) {
      setState(() => _previewPath = '');
      return;
    }
    final render = renders.first;
    final total = state.editFor(widget.projectId)?.totalDurationS ?? 0;
    final at = total > 4 ? (total / 2).clamp(0.1, double.infinity) : 0.5;
    setState(() => _previewAt = at);
    final thumb = await state.loadThumbnail(render.path, atS: at);
    if (!mounted) return;
    setState(() => _previewPath = thumb?.path ?? '');
  }

  Future<void> _decide(String decision) async {
    final reviewer = _reviewer.text.trim();
    if (reviewer.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Enter who is reviewing before deciding.')),
      );
      return;
    }
    setState(() => _busy = true);
    final state = context.read<AppState>();
    final ok = await state.decideReview(
      widget.projectId,
      decision: decision,
      reviewer: reviewer,
      note: _note.text.trim(),
    );
    if (!mounted) return;
    setState(() => _busy = false);
    if (ok) await state.loadRenders(widget.projectId);
  }

  Future<void> _runCompliance() async {
    setState(() => _busy = true);
    final state = context.read<AppState>();
    await state.runCompliance(widget.projectId);
    if (!mounted) return;
    setState(() => _busy = false);
  }

  /// Records a human override. The author comes from the reviewer field so
  /// every override names a person, and the reason is collected by
  /// [_OverrideDialog], which owns its controller's lifecycle.
  Future<void> _override(String decision) async {
    final author = _reviewer.text.trim();
    if (author.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
            content: Text('Enter who is overriding in the Reviewer field first.')),
      );
      return;
    }
    final reason = await showDialog<String>(
      context: context,
      builder: (dialogContext) =>
          _OverrideDialog(allow: decision == 'allow_publish'),
    );
    if (reason == null || !mounted) return;
    // The engine is the single validation authority: an empty reason is
    // rejected there and the error is surfaced below.
    setState(() => _busy = true);
    final state = context.read<AppState>();
    final error = await state.overrideCompliance(
      widget.projectId,
      decision: decision,
      author: author,
      reason: reason,
    );
    if (!mounted) return;
    setState(() => _busy = false);
    if (error != null) {
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(error)));
    }
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final edit = state.editFor(widget.projectId);
    final review = state.reviewFor(widget.projectId);
    final report = state.complianceFor(widget.projectId);
    final transcript = state.transcripts[widget.projectId];
    final editorRenders =
        (state.renders[widget.projectId] ?? const <RenderRecord>[])
            .where((r) => r.fromEditor)
            .toList();
    final render = editorRenders.isEmpty ? null : editorRenders.first;

    return Scaffold(
      appBar: AppBar(
        title: const Text('Review'),
        bottom: PreferredSize(
          preferredSize: const Size.fromHeight(28),
          child: Padding(
            padding: const EdgeInsets.only(left: 16, bottom: 10),
            child: Align(
              alignment: Alignment.centerLeft,
              child: Text(
                edit == null
                    ? 'Loading…'
                    : '${edit.enabledCount}/${edit.segmentCount} segments · '
                        '${edit.totalDurationS.toStringAsFixed(1)}s',
                style: Theme.of(context).textTheme.bodySmall,
              ),
            ),
          ),
        ),
      ),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          InfoCard(
            title: 'Rendered edit',
            icon: Icons.play_circle_outline,
            child: render == null
                ? Text(
                    'Nothing rendered yet. Build a cut in the Editor and press '
                    '"Render edit" to review it here.',
                    style: Theme.of(context).textTheme.bodySmall,
                  )
                : Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      if (_previewPath.isNotEmpty)
                        ClipRRect(
                          borderRadius: BorderRadius.circular(8),
                          child: Image.file(
                            File(_previewPath),
                            key: const Key('review-preview-frame'),
                            height: 320,
                            fit: BoxFit.contain,
                            errorBuilder: (context, error, stack) => SizedBox(
                              height: 120,
                              child: Center(
                                child: Text('Preview frame could not be decoded',
                                    style:
                                        Theme.of(context).textTheme.bodySmall),
                              ),
                            ),
                          ),
                        ),
                      if (_previewPath.isNotEmpty)
                        Padding(
                          padding: const EdgeInsets.only(top: 6, bottom: 8),
                          child: Text(
                            'Real frame extracted at ${_previewAt.toStringAsFixed(1)}s',
                            style: Theme.of(context).textTheme.labelSmall,
                          ),
                        ),
                      KeyValueRow(keyLabel: 'File', value: render.fileName, mono: true),
                      KeyValueRow(keyLabel: 'QC', value: render.qc.summary),
                      KeyValueRow(keyLabel: 'Size', value: render.sizeLabel),
                      KeyValueRow(
                          keyLabel: 'Path',
                          value: render.path.isEmpty ? '-' : render.path,
                          mono: true),
                      if (render.qc.issues.isNotEmpty)
                        for (final issue in render.qc.issues)
                          Text(
                            'QC ${issue['check']}: ${issue['detail']}',
                            style: TextStyle(
                                color: Theme.of(context).colorScheme.error),
                          ),
                    ],
                  ),
          ),
          const SizedBox(height: 12),
          InfoCard(
            title: 'The cut',
            icon: Icons.timeline,
            actions: [
              TextButton.icon(
                onPressed: () => Navigator.push(
                  context,
                  MaterialPageRoute<void>(
                    builder: (_) =>
                        EditorWorkspacePage(projectId: widget.projectId),
                  ),
                ),
                icon: const Icon(Icons.edit_outlined, size: 18),
                label: const Text('Open in editor'),
              ),
            ],
            child: edit == null || edit.isEmpty
                ? Text('The timeline is empty.',
                    style: Theme.of(context).textTheme.bodySmall)
                : Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      for (final segment in edit.segments)
                        Padding(
                          padding: const EdgeInsets.symmetric(vertical: 3),
                          child: Row(
                            children: [
                              Icon(
                                segment.enabled
                                    ? Icons.play_circle_outline
                                    : Icons.pause_circle_outline,
                                size: 16,
                                color: Theme.of(context)
                                    .colorScheme
                                    .onSurfaceVariant,
                              ),
                              const SizedBox(width: 8),
                              Expanded(
                                child: Text(
                                  '${segment.id} · ${segment.windowLabel} · '
                                  '${segment.durationS.toStringAsFixed(1)}s · '
                                  '${segment.cropLabel} · ${segment.gainLabel}',
                                  style:
                                      Theme.of(context).textTheme.bodySmall,
                                ),
                              ),
                            ],
                          ),
                        ),
                    ],
                  ),
          ),
          const SizedBox(height: 12),
          InfoCard(
            title: 'Compliance',
            icon: Icons.policy_outlined,
            child: review == null
                ? Text('Loading…', style: Theme.of(context).textTheme.bodySmall)
                : Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          Expanded(
                            child: Text(
                              'Status: ${review.complianceStatus}',
                              style: Theme.of(context).textTheme.titleSmall,
                            ),
                          ),
                          IconButton(
                            tooltip: 'Run compliance check now',
                            onPressed: _busy ? null : _runCompliance,
                            icon: const Icon(Icons.rule_outlined),
                          ),
                          PopupMenuButton<String>(
                            tooltip: 'Record a human override',
                            enabled: !_busy && review.complianceEvaluated,
                            icon: const Icon(Icons.gavel_outlined),
                            onSelected: _override,
                            itemBuilder: (_) => const [
                              PopupMenuItem(
                                  value: 'allow_publish',
                                  child: Text('Allow publishing')),
                              PopupMenuItem(
                                  value: 'block_publish',
                                  child: Text('Block publishing')),
                            ],
                          ),
                        ],
                      ),
                      const SizedBox(height: 4),
                      Text(review.complianceDetail,
                          style: Theme.of(context).textTheme.bodySmall),
                      if (review.renderBlockers.isNotEmpty) ...[
                        const SizedBox(height: 8),
                        for (final blocker in review.renderBlockers)
                          Text('• $blocker',
                              style:
                                  Theme.of(context).textTheme.bodySmall),
                      ],
                      if (report != null && report.isEvaluated) ...[
                        const SizedBox(height: 8),
                        Text(
                          report.campaignName == null
                              ? 'No campaign attached - checked against default rules.'
                              : 'Campaign: ${report.campaignName}',
                          style: Theme.of(context).textTheme.bodySmall,
                        ),
                        const SizedBox(height: 6),
                        for (final check in report.checks)
                          Padding(
                            padding: const EdgeInsets.symmetric(vertical: 2),
                            child: Row(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Icon(check.icon,
                                    size: 16, color: check.color),
                                const SizedBox(width: 8),
                                Expanded(
                                  child: Text(
                                    '${check.name}: ${check.detail}',
                                    style: Theme.of(context)
                                        .textTheme
                                        .bodySmall,
                                  ),
                                ),
                              ],
                            ),
                          ),
                        const SizedBox(height: 6),
                        Text(
                          report.publishReady
                              ? 'Publish ready: YES - this cut may move to publishing.'
                              : 'Publish ready: NO - do not publish this cut.',
                          style: Theme.of(context).textTheme.bodySmall
                              ?.copyWith(fontWeight: FontWeight.w600),
                        ),
                        if (report.override != null)
                          Text(
                            'Override: '
                            '${report.override!.decision.replaceAll('_', ' ')} '
                            'by ${report.override!.author} - '
                            '${report.override!.reason}',
                            style: Theme.of(context).textTheme.bodySmall,
                          ),
                      ],
                      if (review.canPublish)
                        Padding(
                          padding: const EdgeInsets.only(top: 8),
                          child: Text(
                            'No blockers reported by the engine.',
                            style: Theme.of(context).textTheme.bodySmall,
                          ),
                        ),
                    ],
                  ),
          ),
          const SizedBox(height: 12),
          InfoCard(
            title: 'Transcript',
            icon: Icons.notes,
            child: transcript == null || transcript.segments.isEmpty
                ? Text('No transcript available for this project.',
                    style: Theme.of(context).textTheme.bodySmall)
                : Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      for (final segment
                          in transcript.segments.take(12))
                        Padding(
                          padding: const EdgeInsets.symmetric(vertical: 2),
                          child: Text(
                            '${segment.timeLabel}  ${segment.text}',
                            style: Theme.of(context).textTheme.bodySmall,
                          ),
                        ),
                      if (transcript.segments.length > 12)
                        Text('… ${transcript.segments.length - 12} more segments',
                            style: Theme.of(context).textTheme.labelSmall),
                    ],
                  ),
          ),
          const SizedBox(height: 12),
          InfoCard(
            title: 'Decision',
            icon: Icons.how_to_reg,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                TextField(
                  controller: _reviewer,
                  decoration: const InputDecoration(
                    labelText: 'Reviewer',
                    helperText: 'Recorded with the decision',
                  ),
                ),
                const SizedBox(height: 8),
                TextField(
                  controller: _note,
                  maxLines: 2,
                  decoration: const InputDecoration(
                    labelText: 'Note',
                    helperText: 'What was checked, or what must change',
                  ),
                ),
                const SizedBox(height: 12),
                Wrap(
                  spacing: 8,
                  runSpacing: 8,
                  children: [
                    FilledButton.icon(
                      onPressed: _busy ? null : () => _decide('approved'),
                      icon: const Icon(Icons.check),
                      label: const Text('Approve'),
                    ),
                    OutlinedButton.icon(
                      onPressed: _busy ? null : () => _decide('sent_back'),
                      icon: const Icon(Icons.undo),
                      label: const Text('Send back'),
                    ),
                    OutlinedButton.icon(
                      onPressed: _busy ? null : () => _decide('rejected'),
                      icon: const Icon(Icons.close),
                      label: const Text('Reject'),
                    ),
                  ],
                ),
                if (review != null) ...[
                  const SizedBox(height: 12),
                  Text(
                    'Current: ${review.status}'
                    '${review.decidedBy.isEmpty ? "" : " by ${review.decidedBy}"}'
                    '${review.decidedAt.isEmpty ? "" : " at ${review.decidedAt}"}',
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
                  if (review.history.isNotEmpty) ...[
                    const SizedBox(height: 6),
                    for (final entry in review.history)
                      Text('• ${entry['decision']} - ${entry['note']}',
                          style: Theme.of(context).textTheme.labelSmall),
                  ],
                ],
              ],
            ),
          ),
        ],
      ),
    );
  }
}
/// Collects the reason for a compliance override. A StatefulWidget so the
/// TextEditingController's lifecycle is owned by the widget that uses it —
/// a bare controller disposed by the caller gets read by the TextField
/// during the dialog's exit animation (and throws).
class _OverrideDialog extends StatefulWidget {
  const _OverrideDialog({required this.allow});

  final bool allow;

  @override
  State<_OverrideDialog> createState() => _OverrideDialogState();
}

class _OverrideDialogState extends State<_OverrideDialog> {
  final TextEditingController _reason = TextEditingController();

  @override
  void dispose() {
    _reason.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: Text(widget.allow ? 'Allow publishing' : 'Block publishing'),
      content: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            widget.allow
                ? 'Record a human override that allows publishing despite the '
                    'machine verdict. The reason is stored with your name.'
                : 'Record a human override that blocks publishing even if the '
                    'machine verdict passed.',
          ),
          const SizedBox(height: 12),
          TextField(
            controller: _reason,
            autofocus: true,
            decoration: const InputDecoration(
              labelText: 'Reason',
              border: OutlineInputBorder(),
            ),
          ),
        ],
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context, null),
          child: const Text('Cancel'),
        ),
        FilledButton(
          onPressed: () => Navigator.pop(context, _reason.text.trim()),
          child: const Text('Record override'),
        ),
      ],
    );
  }
}
