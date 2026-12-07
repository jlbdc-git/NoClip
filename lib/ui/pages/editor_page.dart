import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../models/models.dart';
import '../../state/app_state.dart';
import '../widgets/common.dart';

/// Editor (Phase 5): the non-destructive timeline editor. Editing never
/// touches the source media - it edits the EDL (`edit.json`) and rendering
/// produces a real 1080x1920 file from it.
class EditorPage extends StatefulWidget {
  const EditorPage({super.key});

  @override
  State<EditorPage> createState() => _EditorPageState();
}

class _EditorPageState extends State<EditorPage> {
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
        title: const Text('Editor'),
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
              icon: Icons.movie_creation_outlined,
              title: 'No projects to edit',
              message: 'Create a project and import a video first. The editor '
                  'works on the source media without ever modifying it.',
            )
          : ListView.builder(
              padding: const EdgeInsets.all(16),
              itemCount: projects.length,
              itemBuilder: (context, index) {
                final project = projects[index];
                final edit = state.editFor(project.id);
                final hasMedia = (project.sourceMedia?.durationS ?? 0) > 0;
                return Card(
                  child: ListTile(
                    leading: Icon(
                      Icons.movie_creation_outlined,
                      color: hasMedia
                          ? Theme.of(context).colorScheme.primary
                          : Theme.of(context).colorScheme.outline,
                    ),
                    title:
                        Text(project.name, overflow: TextOverflow.ellipsis),
                    subtitle: Text(edit == null
                        ? (hasMedia
                            ? 'no edit yet'
                            : 'import a video before editing')
                        : '${edit.enabledCount}/${edit.segmentCount} segments · '
                            '${edit.totalDurationS.toStringAsFixed(1)}s · '
                            'review: ${edit.review.status}'),
                    trailing: hasMedia
                        ? const Icon(Icons.chevron_right)
                        : null,
                    onTap: hasMedia
                        ? () => Navigator.push(
                              context,
                              MaterialPageRoute<void>(
                                builder: (_) =>
                                    EditorWorkspacePage(projectId: project.id),
                              ),
                            )
                        : null,
                  ),
                );
              },
            ),
    );
  }
}

/// The editor itself: an ordered list of segments with all the edit
/// operations, plus undo/redo and the real edit render.
class EditorWorkspacePage extends StatefulWidget {
  const EditorWorkspacePage({super.key, required this.projectId});

  final String projectId;

  @override
  State<EditorWorkspacePage> createState() => _EditorWorkspacePageState();
}

class _EditorWorkspacePageState extends State<EditorWorkspacePage> {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final state = context.read<AppState>();
      state.loadEdl(widget.projectId);
      state.loadRenders(widget.projectId);
    });
  }

  Future<void> _run(Future<bool> Function(AppState state) action) async {
    final state = context.read<AppState>();
    final ok = await action(state);
    if (!mounted) return;
    if (ok) await state.loadRenders(widget.projectId);
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final edit = state.editFor(widget.projectId);
    final renderJob =
        state.activeJobForProject(widget.projectId, 'edit_render');
    final editorRenders =
        (state.renders[widget.projectId] ?? const <RenderRecord>[])
            .where((r) => r.fromEditor)
            .toList();

    return Scaffold(
      appBar: AppBar(
        title: const Text('Editor'),
        actions: [
          IconButton(
            tooltip: 'Undo',
            onPressed: (edit?.canUndo ?? false) && !state.editing
                ? () => _run((s) => s.undoEdit(widget.projectId))
                : null,
            icon: const Icon(Icons.undo),
          ),
          IconButton(
            tooltip: 'Redo',
            onPressed: (edit?.canRedo ?? false) && !state.editing
                ? () => _run((s) => s.redoEdit(widget.projectId))
                : null,
            icon: const Icon(Icons.redo),
          ),
          const SizedBox(width: 8),
        ],
      ),
      body: edit == null
          ? const Center(child: CircularProgressIndicator())
          : ListView(
              padding: const EdgeInsets.all(16),
              children: [
                _SummaryCard(
                  edit: edit,
                  busy: state.editing,
                  onAdd: () => _addSegment(context, edit),
                  onRender: edit.canRender && !state.editing
                      ? () => _run((s) => s.startEditRender(widget.projectId))
                      : null,
                ),
                if (renderJob != null) ...[
                  const SizedBox(height: 8),
                  Card(
                    child: ListTile(
                      leading: const SizedBox(
                        width: 18,
                        height: 18,
                        child: CircularProgressIndicator(strokeWidth: 2),
                      ),
                      title: Text('Rendering the edit (${renderJob.message})'),subtitle: Text(
                          '${renderJob.progressPct.toStringAsFixed(0)}% · ${renderJob.status}'),
                    ),
                  ),
                ],
                if (editorRenders.isNotEmpty) ...[
                  const SizedBox(height: 8),
                  _LastRenderCard(render: editorRenders.first),
                ],
                const SizedBox(height: 12),
                if (edit.isEmpty)
                  const EmptyState(
                    icon: Icons.timeline_outlined,
                    title: 'The timeline is empty',
                    message: 'Add a window of the source video, then trim, '
                        'split, reorder, reframe and add text. Every change is '
                        'undoable and the source file is never modified.',
                  )
                else
                  for (var i = 0; i < edit.segments.length; i++)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 10),
                      child: _SegmentTile(
                        key: ValueKey('${edit.segments[i].id}-$i'),
                        segment: edit.segments[i],
                        index: i,
                        total: edit.segments.length,
                        busy: state.editing,
                        onApply: (operations) async {
                          await _run(
                              (s) => s.applyEdl(widget.projectId, operations));
                          return true;
                        },
                      ),
                    ),
              ],
            ),
    );
  }

  Future<void> _addSegment(BuildContext context, EditDoc edit) async {
    final values = await showDialog<({double start, double end, String clip})>(
      context: context,
      builder: (_) => const _RangeDialog(
        title: 'Add segment',
        startLabel: 'Start (s)',
        endLabel: 'End (s)',
        askClipId: true,
      ),
    );
    if (values == null || !mounted) return;
    await _run((s) => s.applyEdl(widget.projectId, [
          {
            'op': 'add',
            'args': {
              'clip_id': values.clip,
              'start': values.start,
              'end': values.end,
            },
          },
        ]));
  }
}

class _SummaryCard extends StatelessWidget {
  const _SummaryCard({
    required this.edit,
    required this.busy,
    required this.onAdd,
    required this.onRender,
  });

  final EditDoc edit;
  final bool busy;
  final VoidCallback onAdd;
  final VoidCallback? onRender;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Icon(Icons.timeline, size: 18, color: scheme.primary),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    '${edit.enabledCount} of ${edit.segmentCount} segments · '
                    '${edit.totalDurationS.toStringAsFixed(1)}s',
                    style: Theme.of(context).textTheme.titleSmall,
                  ),
                ),
                _ReviewChip(review: edit.review),
              ],
            ),
            if (edit.review.status != 'not_reviewed') ...[
              const SizedBox(height: 6),
              Text(
                'Last verdict: ${edit.review.status} by '
                '${edit.review.decidedBy.isEmpty ? "?" : edit.review.decidedBy}. '
                'Any edit resets it to not reviewed.',
                style: Theme.of(context).textTheme.bodySmall,
              ),
            ],
            const SizedBox(height: 12),
            Row(
              children: [
                OutlinedButton.icon(
                  onPressed: busy ? null : onAdd,
                  icon: const Icon(Icons.add),
                  label: const Text('Add segment'),
                ),
                const Spacer(),
                FilledButton.icon(
                  onPressed: onRender,
                  icon: const Icon(Icons.movie_filter_outlined),
                  label: const Text('Render edit'),
                ),
              ],
            ),
            if (!edit.canRender)
              Padding(
                padding: const EdgeInsets.only(top: 8),
                child: Text(
                  'Enable at least one segment to render the cut.',
                  style: Theme.of(context).textTheme.bodySmall,
                ),
              ),
          ],
        ),
      ),
    );
  }
}

class _ReviewChip extends StatelessWidget {
  const _ReviewChip({required this.review});

  final EditReview review;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final (color, label) = switch (review.status) {
      'approved' => (Colors.green.shade600, 'approved'),
      'rejected' => (scheme.error, 'rejected'),
      'sent_back' => (Colors.orange.shade700, 'sent back'),
      _ => (scheme.outline, 'not reviewed'),
    };
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
      decoration: BoxDecoration(
        border: Border.all(color: color),
        borderRadius: BorderRadius.circular(12),
      ),
      child: Text(label, style: Theme.of(context).textTheme.labelSmall?.copyWith(color: color)),
    );
  }
}

class _LastRenderCard extends StatelessWidget {
  const _LastRenderCard({required this.render});

  final RenderRecord render;

  @override
  Widget build(BuildContext context) {
    return InfoCard(
      title: 'Last edit render',
      icon: Icons.check_circle_outline,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          KeyValueRow(keyLabel: 'File', value: render.fileName, mono: true),
          KeyValueRow(keyLabel: 'QC', value: render.qc.summary),
          KeyValueRow(
              keyLabel: 'Path', value: render.path.isEmpty ? '-' : render.path, mono: true),
        ],
      ),
    );
  }
}

class _SegmentTile extends StatefulWidget {
  const _SegmentTile({
    super.key,
    required this.segment,
    required this.index,
    required this.total,
    required this.busy,
    required this.onApply,
  });

  final EditSegment segment;
  final int index;
  final int total;
  final bool busy;
  final Future<bool> Function(List<Map<String, dynamic>>) onApply;

  @override
  State<_SegmentTile> createState() => _SegmentTileState();
}

class _SegmentTileState extends State<_SegmentTile> {
  late String _cropMode = widget.segment.cropMode;
  late double _xNorm = widget.segment.cropXNorm;
  late double _zoom = widget.segment.cropZoom;
  late bool _captions = widget.segment.captionsEnabled;
  late String _preset = widget.segment.captionPreset;
  late double _gain = widget.segment.audioGainDb;
  bool _initialised = false;

  // Must match the engine's CAPTION_PRESETS exactly: a value the engine does
  // not know would be silently rendered as "clean".
  static const _presets = [
    'clean',
    'bold',
    'subtitle',
    'minimal',
    'podcast',
    'high_contrast',
    'karaoke',
    'pop',
  ];

  @override
  void initState() {
    super.initState();
    _syncFromSegment();
  }

  @override
  void didUpdateWidget(_SegmentTile oldWidget) {
    super.didUpdateWidget(oldWidget);
    // Only adopt engine values when this segment is not being edited locally.
    if (!_initialised) _syncFromSegment();
  }

  void _syncFromSegment() {
    _initialised = true;
    _cropMode = widget.segment.cropMode;
    _xNorm = widget.segment.cropXNorm;
    _zoom = widget.segment.cropZoom;
    _captions = widget.segment.captionsEnabled;
    _preset = widget.segment.captionPreset;
    _gain = widget.segment.audioGainDb;
  }

  Future<void> _apply() async {
    setState(() => _initialised = false);
    final id = widget.segment.id;
    await widget.onApply([
      {
        'op': 'crop',
        'args': {
          'segment_id': id,
          'mode': _cropMode,
          'x_norm': _xNorm,
          'zoom': _zoom,
        },
      },
      {
        'op': 'captions',
        'args': {'segment_id': id, 'enabled': _captions, 'preset': _preset},
      },
      {
        'op': 'gain',
        'args': {'segment_id': id, 'gain_db': _gain},
      },
    ]);
  }

  Future<void> _editRange({required bool split}) async {
    final values = await showDialog<({double start, double end})>(
      context: context,
      builder: (_) => _RangeDialog(
        title: split ? 'Split segment' : 'Trim segment',
        startLabel: 'Start (s)',
        endLabel: 'End (s)',
        initialStart: widget.segment.sourceStart,
        initialEnd: widget.segment.sourceEnd,
      ),
    );
    if (values == null) return;
    final id = widget.segment.id;
    if (split) {
      await widget.onApply([
        {
          'op': 'split',
          'args': {'segment_id': id, 'at': values.start},
        },
      ]);
    } else {
      await widget.onApply([
        {
          'op': 'trim',
          'args': {'segment_id': id, 'start': values.start, 'end': values.end},
        },
      ]);
    }
  }

  Future<void> _addOverlay() async {
    final overlay = await showDialog<Map<String, dynamic>>(
      context: context,
      builder: (_) => const _OverlayDialog(),
    );
    if (overlay == null) return;
    await widget.onApply([
      {
        'op': 'overlay_add',
        'args': {'segment_id': widget.segment.id, 'overlay': overlay},
      },
    ]);
  }

  Future<void> _confirmDelete() async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: const Text('Delete segment?'),
        content: Text(
            'Remove ${widget.segment.id} (${widget.segment.windowLabel}) from the cut? '
            'This can be undone.'),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(dialogContext, false),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(dialogContext, true),
            child: const Text('Delete'),
          ),
        ],
      ),
    );
    if (confirmed != true) return;
    await widget.onApply([
      {
        'op': 'delete',
        'args': {'segment_id': widget.segment.id},
      },
    ]);
  }

  @override
  Widget build(BuildContext context) {
    final segment = widget.segment;
    final scheme = Theme.of(context).colorScheme;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                CircleAvatar(
                  radius: 14,
                  backgroundColor:
                      segment.enabled ? scheme.primaryContainer : scheme.surfaceContainerHighest,
                  child: Text('${widget.index + 1}',
                      style: Theme.of(context).textTheme.labelSmall),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text('${segment.id} · ${segment.windowLabel}',
                          style: Theme.of(context).textTheme.titleSmall),
                      Text(
                        '${segment.durationS.toStringAsFixed(1)}s · ${segment.cropLabel}',
                        style: Theme.of(context).textTheme.bodySmall,
                      ),
                    ],
                  ),
                ),
                Switch(
                  value: segment.enabled,
                  onChanged: widget.busy
                      ? null
                      : (value) => widget.onApply([
                            {
                              'op': 'enabled',
                              'args': {
                                'segment_id': segment.id,
                                'enabled': value,
                              },
                            },
                          ]),
                ),
                PopupMenuButton<String>(
                  enabled: !widget.busy,
                  tooltip: 'Segment actions',
                  onSelected: (value) async {
                    switch (value) {
                      case 'split':
                        await _editRange(split: true);
                      case 'trim':
                        await _editRange(split: false);
                      case 'delete':
                        await _confirmDelete();
                      case 'up':
                        await widget.onApply([
                          {
                            'op': 'move',
                            'args': {
                              'segment_id': segment.id,
                              'to_index': widget.index - 1,
                            },
                          },
                        ]);
                      case 'down':
                        await widget.onApply([
                          {
                            'op': 'move',
                            'args': {
                              'segment_id': segment.id,
                              'to_index': widget.index + 1,
                            },
                          },
                        ]);
                    }
                  },
                  itemBuilder: (context) => [
                    const PopupMenuItem(value: 'split', child: Text('Split…')),
                    const PopupMenuItem(value: 'trim', child: Text('Trim…')),
                    const PopupMenuDivider(),
                    PopupMenuItem(
                      value: 'up',
                      enabled: widget.index > 0,
                      child: const Text('Move up'),
                    ),
                    PopupMenuItem(
                      value: 'down',
                      enabled: widget.index < widget.total - 1,
                      child: const Text('Move down'),
                    ),
                    const PopupMenuDivider(),
                    const PopupMenuItem(
                        value: 'delete', child: Text('Delete…')),
                  ],
                ),
              ],
            ),
            const Divider(height: 20),
            Row(
              children: [
                Text('Crop', style: Theme.of(context).textTheme.labelMedium),
                const SizedBox(width: 12),
                Expanded(
                  child: DropdownButton<String>(
                    value: _cropMode,
                    isExpanded: true,
                    items: const [
                      DropdownMenuItem(value: 'auto', child: Text('Auto (faces)')),
                      DropdownMenuItem(value: 'center', child: Text('Centre')),
                      DropdownMenuItem(value: 'manual', child: Text('Manual')),
                    ],
                    onChanged: widget.busy
                        ? null
                        : (value) => setState(() => _cropMode = value ?? 'auto'),
                  ),
                ),
              ],
            ),
            if (_cropMode == 'manual') ...[
              _LabelledSlider(
                label: 'Horizontal position',
                value: _xNorm,
                min: 0,
                max: 1,
                caption: '${(_xNorm * 100).round()}%',
                enabled: !widget.busy,
                onChanged: (v) => setState(() => _xNorm = v),
              ),
              _LabelledSlider(
                label: 'Zoom',
                value: _zoom,
                min: 1,
                max: 3,
                caption: '${_zoom.toStringAsFixed(2)}x',
                enabled: !widget.busy,
                onChanged: (v) => setState(() => _zoom = v),
              ),
            ],
            Row(
              children: [
                Expanded(
                  child: SwitchListTile(
                    contentPadding: EdgeInsets.zero,
                    dense: true,
                    title: const Text('Captions'),
                    value: _captions,
                    onChanged: widget.busy
                        ? null
                        : (value) => setState(() => _captions = value),
                  ),
                ),
                Expanded(
                  child: DropdownButtonFormField<String>(
                    initialValue: _preset,
                    decoration: const InputDecoration(
                      labelText: 'Caption style',
                      isDense: true,
                    ),
                    items: _presets
                        .map((p) => DropdownMenuItem(value: p, child: Text(p)))
                        .toList(),
                    onChanged: widget.busy || !_captions
                        ? null
                        : (value) => setState(() => _preset = value ?? 'clean'),
                  ),
                ),
              ],
            ),
            _LabelledSlider(
              label: 'Audio gain',
              value: _gain,
              min: -40,
              max: 20,
              caption: '${_gain > 0 ? '+' : ''}${_gain.toStringAsFixed(1)} dB',
              enabled: !widget.busy,
              onChanged: (v) => setState(() => _gain = v),
            ),
            const SizedBox(height: 4),
            Row(
              children: [
                Icon(Icons.title, size: 16, color: scheme.onSurfaceVariant),
                const SizedBox(width: 6),
                Expanded(
                  child: Text('Text overlays',
                      style: Theme.of(context).textTheme.labelMedium),
                ),
                TextButton.icon(
                  onPressed: widget.busy ? null : _addOverlay,
                  icon: const Icon(Icons.add, size: 18),
                  label: const Text('Add'),
                ),
              ],
            ),
            if (segment.overlays.isEmpty)
              Text('None', style: Theme.of(context).textTheme.bodySmall)
            else
              for (var i = 0; i < segment.overlays.length; i++)
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        '"${segment.overlays[i].text}" · ${segment.overlays[i].size}px '
                        'at (${segment.overlays[i].x}, ${segment.overlays[i].y})',
                        style: Theme.of(context).textTheme.bodySmall,
                      ),
                    ),
                    IconButton(
                      tooltip: 'Remove overlay',
                      iconSize: 18,
                      onPressed: widget.busy
                          ? null
                          : () => widget.onApply([
                                {
                                  'op': 'overlay_remove',
                                  'args': {
                                    'segment_id': segment.id,
                                    'index': i,
                                  },
                                },
                              ]),
                      icon: const Icon(Icons.close),
                    ),
                  ],
                ),
            Align(
              alignment: Alignment.centerRight,
              child: TextButton.icon(
                onPressed: widget.busy ? null : _apply,
                icon: const Icon(Icons.check, size: 18),
                label: const Text('Apply crop, captions and gain'),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _LabelledSlider extends StatelessWidget {
  const _LabelledSlider({
    required this.label,
    required this.value,
    required this.min,
    required this.max,
    required this.caption,
    required this.enabled,
    required this.onChanged,
  });

  final String label;
  final double value;
  final double min;
  final double max;
  final String caption;
  final bool enabled;
  final ValueChanged<double> onChanged;

  @override
  Widget build(BuildContext context) {
    return Row(
      children: [
        SizedBox(
          width: 140,
          child: Text(label, style: Theme.of(context).textTheme.bodySmall),
        ),
        Expanded(
          child: Slider(
            value: value.clamp(min, max),
            min: min,
            max: max,
            onChanged: enabled ? onChanged : null,
          ),
        ),
        SizedBox(
          width: 58,
          child: Text(caption,
              textAlign: TextAlign.right,
              style: Theme.of(context).textTheme.bodySmall),
        ),
      ],
    );
  }
}

class _RangeDialog extends StatefulWidget {
  const _RangeDialog({
    required this.title,
    required this.startLabel,
    required this.endLabel,
    this.initialStart = 0,
    this.initialEnd = 5,
    this.askClipId = false,
  });

  final String title;
  final String startLabel;
  final String endLabel;
  final double initialStart;
  final double initialEnd;
  final bool askClipId;

  @override
  State<_RangeDialog> createState() => _RangeDialogState();
}

class _RangeDialogState extends State<_RangeDialog> {
  late final TextEditingController _start =
      TextEditingController(text: widget.initialStart.toStringAsFixed(2));
  late final TextEditingController _end =
      TextEditingController(text: widget.initialEnd.toStringAsFixed(2));
  final TextEditingController _clip = TextEditingController(text: 'manual');
  String? _error;

  @override
  void dispose() {
    _start.dispose();
    _end.dispose();
    _clip.dispose();
    super.dispose();
  }

  void _submit() {
    final start = double.tryParse(_start.text.trim());
    final end = double.tryParse(_end.text.trim());
    if (start == null || end == null) {
      setState(() => _error = 'Enter both times as numbers, e.g. 4.50');
      return;
    }
    if (end <= start) {
      setState(() => _error = 'The end must be after the start.');
      return;
    }
    Navigator.pop(context,
        (start: start, end: end, clip: _clip.text.trim().isEmpty ? 'manual' : _clip.text.trim()));
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: Text(widget.title),
      content: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          TextField(
            controller: _start,
            keyboardType: const TextInputType.numberWithOptions(decimal: true),
            decoration: InputDecoration(labelText: widget.startLabel),
          ),
          const SizedBox(height: 8),
          TextField(
            controller: _end,
            keyboardType: const TextInputType.numberWithOptions(decimal: true),
            decoration: InputDecoration(labelText: widget.endLabel),
          ),
          if (widget.askClipId) ...[
            const SizedBox(height: 8),
            TextField(
              controller: _clip,
              decoration: const InputDecoration(
                labelText: 'Clip id',
                helperText: 'Free-text tag stored with the segment',
              ),
            ),
          ],
          if (_error != null) ...[
            const SizedBox(height: 8),
            Text(_error!,
                style: TextStyle(color: Theme.of(context).colorScheme.error)),
          ],
        ],
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('Cancel'),
        ),
        FilledButton(onPressed: _submit, child: const Text('Apply')),
      ],
    );
  }
}

class _OverlayDialog extends StatefulWidget {
  const _OverlayDialog();

  @override
  State<_OverlayDialog> createState() => _OverlayDialogState();
}

class _OverlayDialogState extends State<_OverlayDialog> {
  final TextEditingController _text = TextEditingController();
  double _x = 120;
  double _y = 160;
  double _size = 72;
  String? _error;

  @override
  void dispose() {
    _text.dispose();
    super.dispose();
  }

  void _submit() {
    final text = _text.text.trim();
    if (text.isEmpty) {
      setState(() => _error = 'Overlay text is required.');
      return;
    }
    Navigator.pop(context, <String, dynamic>{
      'text': text,
      'x': _x.round(),
      'y': _y.round(),
      'size': _size.round(),
      'color': 'white',
    });
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: const Text('Add text overlay'),
      content: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          TextField(
            controller: _text,
            autofocus: true,
            decoration: const InputDecoration(labelText: 'Text'),
          ),
          _LabelledSlider(
            label: 'X (px)',
            value: _x,
            min: 0,
            max: 900,
            caption: _x.round().toString(),
            enabled: true,
            onChanged: (v) => setState(() => _x = v),
          ),
          _LabelledSlider(
            label: 'Y (px)',
            value: _y,
            min: 0,
            max: 1800,
            caption: _y.round().toString(),
            enabled: true,
            onChanged: (v) => setState(() => _y = v),
          ),
          _LabelledSlider(
            label: 'Font size',
            value: _size,
            min: 12,
            max: 160,
            caption: _size.round().toString(),
            enabled: true,
            onChanged: (v) => setState(() => _size = v),
          ),
          if (_error != null) ...[
            const SizedBox(height: 8),
            Text(_error!,
                style: TextStyle(color: Theme.of(context).colorScheme.error)),
          ],
        ],
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('Cancel'),
        ),
        FilledButton(onPressed: _submit, child: const Text('Add')),
      ],
    );
  }
}