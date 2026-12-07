import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../models/models.dart';
import '../../models/workflow_models.dart';
import '../../state/app_state.dart';
import '../widgets/common.dart';

/// Workflow Automation: configure, execute and inspect persisted workflows.
///
/// The page reads only engine state. Progress is the number of stages the
/// engine actually completed, never a time estimate.
class WorkflowsPage extends StatefulWidget {
  const WorkflowsPage({super.key});

  @override
  State<WorkflowsPage> createState() => _WorkflowsPageState();
}

class _WorkflowsPageState extends State<WorkflowsPage> {
  String? _selectedId;
  String _projectFilter = '';
  Timer? _poll;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _load());
    _poll = Timer.periodic(const Duration(seconds: 8), (_) {
      if (!mounted) return;
      final state = context.read<AppState>();
      if (state.workflows.any((item) => item.isActive)) {
        state.refreshWorkflows();
        final selected = _selected;
        if (selected != null) {
          state.loadWorkflow(selected.projectId, selected.id);
        }
      }
    });
  }

  Future<void> _load() async {
    final state = context.read<AppState>();
    await state.refreshProjects();
    await state.refreshWorkflowTemplates();
    await state.refreshWorkflows();
    _keepSelection();
  }

  void _keepSelection() {
    final workflows = context.read<AppState>().workflows;
    if (workflows.isEmpty) {
      setState(() => _selectedId = null);
      return;
    }
    final found = workflows.any((item) => item.id == _selectedId);
    if (!found) {
      setState(() => _selectedId = workflows.first.id);
    }
  }

  WorkflowRecord? get _selected {
    for (final item in context.watch<AppState>().workflows) {
      if (item.id == _selectedId) return item;
    }
    return null;
  }

  @override
  void dispose() {
    _poll?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final selected = _selected;
    final workflows = state.workflows
        .where((item) =>
            _projectFilter.isEmpty || item.projectId == _projectFilter)
        .toList();
    final projects = {
      for (final project in state.projects) project.id: project.name,
    };

    return Scaffold(
      appBar: AppBar(
        title: const Text('Workflow Automation'),
        actions: [
          IconButton(
            tooltip: 'Refresh',
            onPressed: _load,
            icon: const Icon(Icons.refresh),
          ),
          IconButton(
            tooltip: 'Workflow templates',
            onPressed: () => _openTemplates(context),
            icon: const Icon(Icons.dashboard_customize_outlined),
          ),
          const SizedBox(width: 8),
        ],
      ),
      floatingActionButton: FloatingActionButton.extended(
        onPressed: () => _openBuilder(context),
        icon: const Icon(Icons.account_tree_outlined),
        label: const Text('New workflow'),
      ),
      body: RefreshIndicator(
        onRefresh: _load,
        child: LayoutBuilder(
          builder: (context, constraints) {
            final wide = constraints.maxWidth >= 1050;
            final list = _WorkflowList(
              workflows: workflows,
              projects: projects,
              selectedId: _selectedId,
              projectFilter: _projectFilter,
              onFilter: (value) => setState(() => _projectFilter = value),
              onSelect: (workflow) {
                setState(() => _selectedId = workflow.id);
                context.read<AppState>().loadWorkflow(
                      workflow.projectId,
                      workflow.id,
                    );
              },
            );
            final detail = selected == null
                ? const EmptyState(
                    icon: Icons.account_tree_outlined,
                    title: 'No workflow selected',
                    message: 'Create a workflow from a template, or select one '
                        'from the list to inspect its persisted state.',
                  )
                : _WorkflowDetail(
                    key: ValueKey('workflow-detail-${selected.id}'),
                    workflow: selected,
                    artifacts: state.workflowArtifactsFor(
                      selected.projectId,
                      selected.id,
                    ),
                    projectName: projects[selected.projectId] ?? 'Project',
                    busy: state.busyWorkflow,
                    onRefresh: () => context
                        .read<AppState>()
                        .loadWorkflow(selected.projectId, selected.id),
                    onEdit: () => _openBuilder(context, workflow: selected),
                  );
            if (!wide) {
              return ListView(
                padding: const EdgeInsets.fromLTRB(16, 16, 16, 96),
                children: [
                  _SummaryStrip(state: state),
                  const SizedBox(height: 12),
                  SizedBox(height: 330, child: list),
                  const SizedBox(height: 12),
                  detail,
                ],
              );
            }
            return Padding(
              padding: const EdgeInsets.fromLTRB(16, 16, 16, 96),
              child: Column(
                children: [
                  _SummaryStrip(state: state),
                  const SizedBox(height: 12),
                  Expanded(
                    child: Row(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        SizedBox(width: 390, child: list),
                        const SizedBox(width: 12),
                        Expanded(
                          child: Card(
                            clipBehavior: Clip.antiAlias,
                            child: detail,
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            );
          },
        ),
      ),
    );
  }

  Future<void> _openBuilder(
    BuildContext context, {
    WorkflowRecord? workflow,
  }) async {
    final state = context.read<AppState>();
    final result = await showDialog<Map<String, dynamic>>(
      context: context,
      barrierDismissible: false,
      builder: (_) => _WorkflowBuilderDialog(
        projects: state.projects,
        templates: state.workflowTemplates,
        workflow: workflow,
      ),
    );
    if (result == null || !mounted) return;
    final config = result['config'] as Map<String, dynamic>;
    final saveTemplate = result['save_template'] == true;
    if (saveTemplate) {
      await state.saveWorkflowTemplate({
        'name': result['template_name'],
        'description': result['template_description'] ?? '',
        'config': config,
      });
    }
    final editing = result['editing_workflow'] as WorkflowRecord?;
    if (editing != null) {
      await state.updateWorkflow(
        editing.projectId,
        editing.id,
        {'name': result['name'], 'config': config},
      );
      return;
    }
    final id = await state.createWorkflow(
      projectId: result['project_id']?.toString() ?? '',
      name: result['name']?.toString() ?? '',
      templateId: result['template_id']?.toString() ?? '',
      config: config,
    );
    if (id != null && mounted) {
      setState(() => _selectedId = id);
    }
  }

  Future<void> _openTemplates(BuildContext context) async {
    final state = context.read<AppState>();
    await state.refreshWorkflowTemplates();
    if (!context.mounted) return;
    await showDialog<void>(
      context: context,
      builder: (_) => _TemplateDialog(
        templates: state.workflowTemplates,
        onEdit: (template) async {
          Navigator.of(context).pop();
          await _editTemplate(context, template);
        },
      ),
    );
  }

  Future<void> _editTemplate(
    BuildContext context,
    WorkflowTemplate template,
  ) async {
    final state = context.read<AppState>();
    final result = await showDialog<Map<String, dynamic>>(
      context: context,
      builder: (_) => _WorkflowBuilderDialog(
        projects: state.projects,
        templates: state.workflowTemplates,
        editingTemplate: template,
      ),
    );
    if (result == null) return;
    await state.saveWorkflowTemplate({
      'id': template.id,
      'name': result['name'],
      'description': result['template_description'] ?? '',
      'config': result['config'],
    });
  }
}

// ---------------------------------------------------------------------------
// Overview
// ---------------------------------------------------------------------------

class _SummaryStrip extends StatelessWidget {
  const _SummaryStrip({required this.state});

  final AppState state;

  @override
  Widget build(BuildContext context) {
    final summary = state.workflowSummary;
    final values = [
      ('Active', summary?.active ?? 0, Icons.play_circle_outline),
      ('Awaiting approval', summary?.awaitingApproval ?? 0, Icons.fact_check),
      ('Queued', summary?.queued ?? 0, Icons.schedule),
      ('Failed', summary?.failed ?? 0, Icons.error_outline),
      ('Completed', summary?.completed ?? 0, Icons.check_circle_outline),
    ];
    return Wrap(
      spacing: 8,
      runSpacing: 8,
      children: [
        for (final (label, count, icon) in values)
          Chip(
            avatar: Icon(icon, size: 16),
            label: Text('$label $count'),
          ),
        if (state.loadingWorkflows)
          const Chip(
            avatar: SizedBox(
              width: 14,
              height: 14,
              child: CircularProgressIndicator(strokeWidth: 2),
            ),
            label: Text('Refreshing'),
          ),
      ],
    );
  }
}

class _WorkflowList extends StatelessWidget {
  const _WorkflowList({
    required this.workflows,
    required this.projects,
    required this.selectedId,
    required this.projectFilter,
    required this.onFilter,
    required this.onSelect,
  });

  final List<WorkflowRecord> workflows;
  final Map<String, String> projects;
  final String? selectedId;
  final String projectFilter;
  final ValueChanged<String> onFilter;
  final ValueChanged<WorkflowRecord> onSelect;

  @override
  Widget build(BuildContext context) {
    return Card(
      clipBehavior: Clip.antiAlias,
      child: Column(
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(12, 10, 12, 8),
            child: Row(
              children: [
                Expanded(
                  child: DropdownButtonFormField<String>(
                    key: ValueKey('workflow-filter-$projectFilter'),
                    initialValue: projectFilter,
                    isExpanded: true,
                    decoration: const InputDecoration(
                      labelText: 'Project filter',
                      isDense: true,
                      border: OutlineInputBorder(),
                    ),
                    items: [
                      const DropdownMenuItem(value: '', child: Text('All projects')),
                      for (final entry in projects.entries)
                        DropdownMenuItem(
                          value: entry.key,
                          child: Text(entry.value, overflow: TextOverflow.ellipsis),
                        ),
                    ],
                    onChanged: (value) => onFilter(value ?? ''),
                  ),
                ),
              ],
            ),
          ),
          const Divider(height: 1),
          Expanded(
            child: workflows.isEmpty
                ? const EmptyState(
                    icon: Icons.playlist_add,
                    title: 'No workflows yet',
                    message: 'Build a workflow from a template. It will survive '
                        'app restarts because execution lives in the engine.',
                  )
                : ListView.separated(
                    padding: const EdgeInsets.all(8),
                    itemCount: workflows.length,
                    separatorBuilder: (_, _) => const SizedBox(height: 6),
                    itemBuilder: (context, index) {
                      final workflow = workflows[index];
                      final selected = workflow.id == selectedId;
                      return Material(
                        color: selected
                            ? Theme.of(context)
                                .colorScheme
                                .secondaryContainer
                            : Colors.transparent,
                        borderRadius: BorderRadius.circular(10),
                        child: InkWell(
                          borderRadius: BorderRadius.circular(10),
                          onTap: () => onSelect(workflow),
                          child: Padding(
                            padding: const EdgeInsets.all(10),
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Row(
                                  children: [
                                    Expanded(
                                      child: Text(
                                        workflow.name,
                                        maxLines: 1,
                                        overflow: TextOverflow.ellipsis,
                                        style: const TextStyle(
                                          fontWeight: FontWeight.w600,
                                        ),
                                      ),
                                    ),
                                    _StatusPill(status: workflow.status),
                                  ],
                                ),
                                const SizedBox(height: 3),
                                Text(
                                  '${projects[workflow.projectId] ?? workflow.projectId} · '
                                  '${workflow.templateName}',
                                  maxLines: 1,
                                  overflow: TextOverflow.ellipsis,
                                  style: Theme.of(context).textTheme.bodySmall,
                                ),
                                const SizedBox(height: 7),
                                LinearProgressIndicator(
                                  value: workflow.progressPercent / 100,
                                  minHeight: 4,
                                ),
                                const SizedBox(height: 4),
                                Text(
                                  '${workflow.stageSummary} · '
                                  '${workflow.currentStage ?? 'no current stage'}',
                                  style: Theme.of(context).textTheme.labelSmall,
                                ),
                              ],
                            ),
                          ),
                        ),
                      );
                    },
                  ),
          ),
        ],
      ),
    );
  }
}

// ---------------------------------------------------------------------------
// Detail
// ---------------------------------------------------------------------------

class _WorkflowDetail extends StatelessWidget {
  const _WorkflowDetail({
    super.key,
    required this.workflow,
    required this.artifacts,
    required this.projectName,
    required this.busy,
    required this.onRefresh,
    required this.onEdit,
  });

  final WorkflowRecord workflow;
  final Map<String, dynamic>? artifacts;
  final String projectName;
  final bool busy;
  final Future<bool> Function() onRefresh;
  final VoidCallback onEdit;

  @override
  Widget build(BuildContext context) {
    final state = context.read<AppState>();
    final error = workflow.error;
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    workflow.name,
                    style: Theme.of(context).textTheme.titleLarge,
                  ),
                  Text(
                    '$projectName · ${workflow.templateName}',
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
                ],
              ),
            ),
            _StatusPill(status: workflow.status),
            const SizedBox(width: 8),
            IconButton(
              tooltip: 'Refresh details',
              onPressed: busy ? null : onRefresh,
              icon: const Icon(Icons.refresh),
            ),
          ],
        ),
        if (workflow.status == 'DRAFT') ...[
          const SizedBox(height: 4),
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton.icon(
              onPressed: onEdit,
              icon: const Icon(Icons.edit_outlined, size: 18),
              label: const Text('Edit draft'),
            ),
          ),
        ],
        const SizedBox(height: 10),
        Row(
          children: [
            Expanded(
              child: LinearProgressIndicator(
                value: workflow.progressPercent / 100,
                minHeight: 8,
              ),
            ),
            const SizedBox(width: 12),
            Text(
              '${workflow.progressPercent.toStringAsFixed(0)}% · '
              '${workflow.stageSummary}',
              style: Theme.of(context).textTheme.labelSmall,
            ),
          ],
        ),
        const SizedBox(height: 8),
        Text(
          'Progress counts completed stages only. No time estimate is shown '
          'unless the engine has measured data for the active job.',
          style: Theme.of(context).textTheme.bodySmall?.copyWith(
                color: Theme.of(context).colorScheme.onSurfaceVariant,
              ),
        ),
        const SizedBox(height: 10),
        Wrap(
          spacing: 8,
          runSpacing: 6,
          children: [
            if (workflow.canStart)
              FilledButton.icon(
                onPressed: busy
                    ? null
                    : () => _run(
                          context,
                          () => state.startWorkflow(
                            workflow.projectId,
                            workflow.id,
                          ),
                        ),
                icon: const Icon(Icons.play_arrow, size: 18),
                label: const Text('Start'),
              ),
            if (workflow.canResume)
              FilledButton.icon(
                onPressed: busy
                    ? null
                    : () => _run(
                          context,
                          () => state.resumeWorkflow(
                            workflow.projectId,
                            workflow.id,
                          ),
                        ),
                icon: const Icon(Icons.play_arrow, size: 18),
                label: Text(workflow.needsApproval ? 'Resume & check approval' : 'Resume'),
              ),
            if (workflow.canPause)
              OutlinedButton.icon(
                onPressed: busy
                    ? null
                    : () => _run(
                          context,
                          () => state.pauseWorkflow(
                            workflow.projectId,
                            workflow.id,
                          ),
                        ),
                icon: const Icon(Icons.pause, size: 18),
                label: const Text('Pause'),
              ),
            if (workflow.canRetry)
              OutlinedButton.icon(
                onPressed: busy
                    ? null
                    : () => _run(
                          context,
                          () => state.retryWorkflow(
                            workflow.projectId,
                            workflow.id,
                          ),
                        ),
                icon: const Icon(Icons.replay, size: 18),
                label: const Text('Retry'),
              ),
            if (workflow.canCancel)
              OutlinedButton.icon(
                onPressed: busy
                    ? null
                    : () => _run(
                          context,
                          () => state.cancelWorkflow(
                            workflow.projectId,
                            workflow.id,
                          ),
                        ),
                icon: const Icon(Icons.stop_circle_outlined, size: 18),
                label: const Text('Cancel'),
              ),
            if (workflow.canDelete)
              TextButton.icon(
                onPressed: busy
                    ? null
                    : () async {
                        final confirmed = await showDialog<bool>(
                          context: context,
                          builder: (_) => AlertDialog(
                            title: const Text('Delete workflow?'),
                            content: const Text(
                              'The workflow record is removed. Project artifacts, '
                              'renders, reviews and publications are preserved.',
                            ),
                            actions: [
                              TextButton(
                                onPressed: () => Navigator.pop(context, false),
                                child: const Text('Cancel'),
                              ),
                              FilledButton(
                                onPressed: () => Navigator.pop(context, true),
                                child: const Text('Delete'),
                              ),
                            ],
                          ),
                        );
                        if (confirmed == true && context.mounted) {
                          await state.deleteWorkflow(
                            workflow.projectId,
                            workflow.id,
                          );
                        }
                      },
                icon: const Icon(Icons.delete_outline, size: 18),
                label: const Text('Delete'),
              ),
          ],
        ),
        if (error != null) ...[
          const SizedBox(height: 12),
          Card(
            color: Theme.of(context).colorScheme.errorContainer,
            child: Padding(
              padding: const EdgeInsets.all(12),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    '${error['code'] ?? 'ERROR'} · ${error['stage'] ?? 'workflow'}',
                    style: TextStyle(
                      color: Theme.of(context).colorScheme.onErrorContainer,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                  const SizedBox(height: 4),
                  Text(
                    '${error['message'] ?? ''}',
                    style: TextStyle(
                      color: Theme.of(context).colorScheme.onErrorContainer,
                    ),
                  ),
                  if ((error['requires_user_action'] ?? '').toString().isNotEmpty) ...[
                    const SizedBox(height: 6),
                    Text(
                      'Action: ${error['requires_user_action']}',
                      style: TextStyle(
                        color: Theme.of(context).colorScheme.onErrorContainer,
                      ),
                    ),
                  ],
                  const SizedBox(height: 4),
                  Text(
                    'Retry safe: ${error['retry_safe'] == true ? 'yes' : 'no'} · '
                    'previous artifacts preserved',
                    style: Theme.of(context).textTheme.labelSmall?.copyWith(
                          color: Theme.of(context).colorScheme.onErrorContainer,
                        ),
                  ),
                ],
              ),
            ),
          ),
        ],
        const SizedBox(height: 14),
        InfoCard(
          title: 'Stages',
          icon: Icons.account_tree_outlined,
          child: Column(
            children: [
              for (final stage in workflow.stages) _StageRow(stage: stage),
            ],
          ),
        ),
        const SizedBox(height: 12),
        _ArtifactsCard(artifacts: artifacts),
      ],
    );
  }

  Future<void> _run(BuildContext context, Future<bool> Function() action) async {
    await action();
    if (context.mounted) await onRefresh();
  }
}

class _StageRow extends StatelessWidget {
  const _StageRow({required this.stage});

  final WorkflowStage stage;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final (icon, color) = switch (stage.status) {
      'SUCCEEDED' => (Icons.check_circle, Colors.green.shade600),
      'SKIPPED' => (Icons.skip_next, scheme.outline),
      'FAILED' => (Icons.error, scheme.error),
      'RUNNING' => (Icons.sync, scheme.primary),
      'WAITING_FOR_APPROVAL' => (Icons.fact_check, scheme.tertiary),
      'CANCELLED' => (Icons.cancel, scheme.outline),
      _ => (Icons.radio_button_unchecked, scheme.outline),
    };
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 5),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(icon, size: 18, color: color),
          const SizedBox(width: 8),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        stage.name,
                        style: const TextStyle(fontWeight: FontWeight.w500),
                      ),
                    ),
                    Text(
                      stage.status,
                      style: Theme.of(context).textTheme.labelSmall?.copyWith(
                            color: color,
                            fontWeight: FontWeight.w600,
                          ),
                    ),
                    if (stage.attempts > 1) ...[
                      const SizedBox(width: 6),
                      Text(
                        'attempt ${stage.attempts}',
                        style: Theme.of(context).textTheme.labelSmall,
                      ),
                    ],
                  ],
                ),
                if (stage.message.isNotEmpty)
                  Text(
                    stage.message,
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
                if (stage.errorMessage.isNotEmpty)
                  Text(
                    stage.errorMessage,
                    style: Theme.of(context).textTheme.bodySmall?.copyWith(
                          color: scheme.error,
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

class _ArtifactsCard extends StatelessWidget {
  const _ArtifactsCard({required this.artifacts});

  final Map<String, dynamic>? artifacts;

  @override
  Widget build(BuildContext context) {
    final data = artifacts ?? const <String, dynamic>{};
    final research = data['research'] is Map
        ? Map<String, dynamic>.from(data['research'] as Map)
        : const <String, dynamic>{};
    final ranking = data['ranking'] is Map
        ? Map<String, dynamic>.from(data['ranking'] as Map)
        : const <String, dynamic>{};
    final render = data['render'] is Map
        ? Map<String, dynamic>.from(data['render'] as Map)
        : const <String, dynamic>{};
    final review = data['review'] is Map
        ? Map<String, dynamic>.from(data['review'] as Map)
        : const <String, dynamic>{};
    final publication = data['publication'] is Map
        ? Map<String, dynamic>.from(data['publication'] as Map)
        : const <String, dynamic>{};
    final analytics = data['analytics'] is Map
        ? Map<String, dynamic>.from(data['analytics'] as Map)
        : const <String, dynamic>{};
    final qc = render['qc'] is Map
        ? Map<String, dynamic>.from(render['qc'] as Map)
        : const <String, dynamic>{};

    final rows = <(String, String)>[
      if (research.isNotEmpty)
        ('Research', '${research['sources'] ?? 0} sources · '
            '${research['evidence'] ?? 0} evidence · '
            '${research['searches'] ?? 0} searches'),
      if (ranking.isNotEmpty)
        ('Ranking', '${ranking['title'] ?? ranking['id'] ?? 'unavailable'} · '
            '${ranking['candidate_count'] ?? (ranking['counts'] is Map ? (ranking['counts'] as Map)['candidates'] : 0)} candidates'),
      if (render.isNotEmpty)
        ('Render', '${render['render_id'] ?? render['path'] ?? 'recorded'} · '
            '${render['width'] ?? '?'}x${render['height'] ?? '?'} · '
            '${render['duration_s'] ?? '?'}s'),
      if (qc.isNotEmpty)
        ('QC', '${qc['passed'] == true ? 'passed' : 'failed'} · '
            '${qc['summary'] ?? ''}'),
      if (review.isNotEmpty)
        ('Review', '${review['status'] ?? 'pending'} · '
            '${review['decided_by'] ?? 'unassigned'}'),
      if (publication.isNotEmpty)
        ('Publication', '${publication['state'] ?? 'unknown'} · '
            '${publication['url'] ?? publication['video_id'] ?? 'no video id'}'),
      if (analytics.isNotEmpty)
        ('Analytics', 'configured=${analytics['configured'] == true} · '
            'connected=${analytics['connected'] == true} · '
            'videos=${analytics['videos_tracked'] ?? 0}'),
    ];
    return InfoCard(
      title: 'Artifacts & records',
      icon: Icons.inventory_2_outlined,
      child: rows.isEmpty
          ? const Text(
              'No artifacts yet. Stage results appear here as the engine '
              'persists them.',
            )
          : Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                for (final (label, value) in rows)
                  KeyValueRow(keyLabel: label, value: value),
                if (publication['error'] is Map)
                  Text(
                    'Publication error: '
                    '${(publication['error'] as Map)['message'] ?? ''}',
                    style: TextStyle(
                      color: Theme.of(context).colorScheme.error,
                    ),
                  ),
              ],
            ),
    );
  }
}

// ---------------------------------------------------------------------------
// Templates
// ---------------------------------------------------------------------------

class _TemplateDialog extends StatelessWidget {
  const _TemplateDialog({
    required this.templates,
    required this.onEdit,
  });

  final List<WorkflowTemplate> templates;
  final ValueChanged<WorkflowTemplate> onEdit;

  @override
  Widget build(BuildContext context) {
    final state = context.read<AppState>();
    return AlertDialog(
      title: const Text('Workflow templates'),
      content: SizedBox(
        width: 640,
        height: 480,
        child: ListView(
          children: [
            for (final template in templates)
              Card(
                child: ListTile(
                  leading: Icon(
                    template.builtin ? Icons.verified_outlined : Icons.tune,
                  ),
                  title: Text(template.name),
                  subtitle: Text(
                    '${template.description.isEmpty ? 'No description' : template.description}\n'
                    '${template.builtin ? 'Built-in · read-only' : 'Custom template'}',
                  ),
                  isThreeLine: true,
                  trailing: Wrap(
                    spacing: 4,
                    children: [
                      if (!template.builtin)
                        IconButton(
                          tooltip: 'Edit template',
                          onPressed: () => onEdit(template),
                          icon: const Icon(Icons.edit_outlined),
                        ),
                      IconButton(
                        tooltip: 'Duplicate template',
                        onPressed: () => state.duplicateWorkflowTemplate(template.id),
                        icon: const Icon(Icons.copy_outlined),
                      ),
                      if (!template.builtin)
                        IconButton(
                          tooltip: 'Delete template',
                          onPressed: () => state.deleteWorkflowTemplate(template.id),
                          icon: const Icon(Icons.delete_outline),
                        ),
                    ],
                  ),
                ),
              ),
          ],
        ),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('Close'),
        ),
      ],
    );
  }
}

// ---------------------------------------------------------------------------
// Builder
// ---------------------------------------------------------------------------

class _WorkflowBuilderDialog extends StatefulWidget {
  const _WorkflowBuilderDialog({
    required this.projects,
    required this.templates,
    this.workflow,
    this.editingTemplate,
  });

  final List<ProjectSummary> projects;
  final List<WorkflowTemplate> templates;
  final WorkflowRecord? workflow;
  final WorkflowTemplate? editingTemplate;

  @override
  State<_WorkflowBuilderDialog> createState() => _WorkflowBuilderDialogState();
}

class _WorkflowBuilderDialogState extends State<_WorkflowBuilderDialog> {
  late Map<String, dynamic> _config;
  late String _templateId;
  late String _projectId;
  late final TextEditingController _name;
  late final TextEditingController _description;
  late final TextEditingController _query;
  late final TextEditingController _rankingTitle;
  late final TextEditingController _criteria;
  late final TextEditingController _publishTitle;
  late final TextEditingController _publishDescription;
  late final TextEditingController _tags;
  late final TextEditingController _category;
  late final TextEditingController _templateName;
  late final TextEditingController _templateDescription;
  late String _format;
  late String _orientation;
  late String _contentPreset;
  late String _privacy;
  bool _saveTemplate = false;

  bool get _editingTemplate => widget.editingTemplate != null;

  @override
  void initState() {
    super.initState();
    final source = widget.editingTemplate?.config ??
        widget.workflow?.config ??
        widget.templates.firstOrNull?.config ??
        const <String, dynamic>{};
    _config = _deepCopy(source);
    _templateId = widget.workflow?.templateId ??
        widget.editingTemplate?.id ??
        widget.templates.firstOrNull?.id ??
        '';
    _projectId = widget.workflow?.projectId ??
        (widget.projects.firstOrNull?.id ?? '');
    _name = TextEditingController(
      text: widget.editingTemplate?.name ?? widget.workflow?.name ?? '',
    );
    _description = TextEditingController(
      text: widget.editingTemplate?.description ?? '',
    );
    final research = _map(_config['research']);
    final ranking = _map(_config['ranking']);
    final publish = _map(_config['publish']);
    final render = _map(_config['render']);
    _query = TextEditingController(text: research['query']?.toString() ?? '');
    _rankingTitle = TextEditingController(
      text: ranking['title']?.toString() ?? widget.workflow?.name ?? '',
    );
    _criteria = TextEditingController(text: _criteriaText(ranking['criteria']));
    _publishTitle =
        TextEditingController(text: publish['title']?.toString() ?? '');
    _publishDescription = TextEditingController(
      text: publish['description']?.toString() ?? '',
    );
    _tags = TextEditingController(
      text: ((publish['tags'] as List?) ?? const [])
          .map((tag) => tag.toString())
          .join(', '),
    );
    _category =
        TextEditingController(text: publish['category_id']?.toString() ?? '22');
    _templateName = TextEditingController(
      text: widget.editingTemplate?.name ?? '',
    );
    _templateDescription = TextEditingController(
      text: widget.editingTemplate?.description ?? '',
    );
    _format = ranking['format']?.toString() ?? 'top10';
    _orientation = ranking['orientation']?.toString() ?? 'vertical';
    _contentPreset = render['content_preset']?.toString() ?? 'general';
    _privacy = publish['privacy']?.toString() ?? 'private';
  }

  @override
  void dispose() {
    for (final controller in [
      _name,
      _description,
      _query,
      _rankingTitle,
      _criteria,
      _publishTitle,
      _publishDescription,
      _tags,
      _category,
      _templateName,
      _templateDescription,
    ]) {
      controller.dispose();
    }
    super.dispose();
  }

  void _selectTemplate(String? id) {
    if (id == null) return;
    final template = widget.templates.firstWhere((item) => item.id == id);
    setState(() {
      _templateId = id;
      _config = _deepCopy(template.config);
      _applyConfigToControllers();
      if (_name.text.trim().isEmpty) _name.text = template.name;
    });
  }

  void _applyConfigToControllers() {
    final research = _map(_config['research']);
    final ranking = _map(_config['ranking']);
    final publish = _map(_config['publish']);
    final render = _map(_config['render']);
    _query.text = research['query']?.toString() ?? '';
    _rankingTitle.text = ranking['title']?.toString() ?? _name.text;
    _criteria.text = _criteriaText(ranking['criteria']);
    _publishTitle.text = publish['title']?.toString() ?? '';
    _publishDescription.text = publish['description']?.toString() ?? '';
    _tags.text = ((publish['tags'] as List?) ?? const [])
        .map((tag) => tag.toString())
        .join(', ');
    _category.text = publish['category_id']?.toString() ?? '22';
    _format = ranking['format']?.toString() ?? 'top10';
    _orientation = ranking['orientation']?.toString() ?? 'vertical';
    _contentPreset = render['content_preset']?.toString() ?? 'general';
    _privacy = publish['privacy']?.toString() ?? 'private';
  }

  void _toggle(String stage, bool value) {
    final section = _map(_config[stage]);
    section['enabled'] = value;
    if (stage == 'review' && value) section['required'] = true;
    _config[stage] = section;
    setState(() {});
  }

  bool _enabled(String stage) => _map(_config[stage])['enabled'] != false;

  Map<String, dynamic> _result() {
    final name = _editingTemplate ? _templateName.text.trim() : _name.text.trim();
    final research = _map(_config['research']);
    research['query'] = _query.text.trim();
    final ranking = _map(_config['ranking']);
    ranking['title'] = _rankingTitle.text.trim();
    ranking['format'] = _format;
    ranking['orientation'] = _orientation;
    ranking['criteria'] = _parseCriteria(_criteria.text);
    final render = _map(_config['render']);
    render['content_preset'] = _contentPreset;
    final publish = _map(_config['publish']);
    publish['title'] = _publishTitle.text.trim();
    publish['description'] = _publishDescription.text.trim();
    publish['tags'] = _tags.text
        .split(',')
        .map((tag) => tag.trim())
        .where((tag) => tag.isNotEmpty)
        .toList();
    publish['category_id'] = _category.text.trim();
    publish['privacy'] = _privacy;
    _config['research'] = research;
    _config['ranking'] = ranking;
    _config['render'] = render;
    _config['publish'] = publish;
    return {
      'project_id': _projectId,
      'name': name,
      'template_id': _templateId,
      'config': _config,
      'save_template': _saveTemplate && !_editingTemplate,
      'template_name': _templateName.text.trim().isEmpty
          ? '$name template'
          : _templateName.text.trim(),
      'template_description': _templateDescription.text.trim(),
      'editing_workflow': widget.workflow,
    };
  }

  void _submit() {
    final result = _result();
    if ((result['name'] as String).isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('A workflow needs a name.')),
      );
      return;
    }
    if (!_editingTemplate && _projectId.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Create a project first.')),
      );
      return;
    }
    if (_map(_config['publish'])['enabled'] == true &&
        _map(_config['review'])['enabled'] == false) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Publishing requires the Review & Approval gate.'),
        ),
      );
      return;
    }
    Navigator.pop(context, result);
  }

  @override
  Widget build(BuildContext context) {
    final title = _editingTemplate
        ? 'Edit workflow template'
        : widget.workflow == null
            ? 'New workflow'
            : 'Edit workflow draft';
    return AlertDialog(
      title: Text(title),
      content: SizedBox(
        width: 760,
        height: 620,
        child: ListView(
          children: [
            if (_editingTemplate) ...[
              TextField(
                controller: _templateName,
                decoration: const InputDecoration(
                  labelText: 'Template name',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 8),
              TextField(
                controller: _templateDescription,
                maxLines: 2,
                decoration: const InputDecoration(
                  labelText: 'Description',
                  border: OutlineInputBorder(),
                ),
              ),
            ] else ...[
              Row(
                children: [
                  Expanded(
                    child: DropdownButtonFormField<String>(
                      key: ValueKey('workflow-project-$_projectId'),
                      initialValue: _projectId.isEmpty ? null : _projectId,
                      isExpanded: true,
                      decoration: const InputDecoration(
                        labelText: 'Project',
                        border: OutlineInputBorder(),
                      ),
                      items: [
                        for (final project in widget.projects)
                          DropdownMenuItem(
                            value: project.id,
                            child: Text(
                              project.name,
                              overflow: TextOverflow.ellipsis,
                            ),
                          ),
                      ],
                      onChanged: (value) =>
                          setState(() => _projectId = value ?? ''),
                    ),
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: DropdownButtonFormField<String>(
                      key: ValueKey('workflow-template-$_templateId'),
                      initialValue: _templateId.isEmpty ? null : _templateId,
                      isExpanded: true,
                      decoration: const InputDecoration(
                        labelText: 'Template',
                        border: OutlineInputBorder(),
                      ),
                      items: [
                        for (final template in widget.templates)
                          DropdownMenuItem(
                            value: template.id,
                            child: Text(
                              template.name,
                              overflow: TextOverflow.ellipsis,
                            ),
                          ),
                      ],
                      onChanged: _selectTemplate,
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 8),
              TextField(
                controller: _name,
                decoration: const InputDecoration(
                  labelText: 'Workflow name',
                  border: OutlineInputBorder(),
                ),
              ),
            ],
            const SizedBox(height: 12),
            Text('Stages', style: Theme.of(context).textTheme.titleSmall),
            const SizedBox(height: 4),
            Wrap(
              spacing: 8,
              runSpacing: 4,
              children: [
                _stageSwitch('research', 'Research'),
                _stageSwitch('ranking', 'Ranking'),
                _stageSwitch('production', 'Production'),
                _stageSwitch('render', 'Render'),
                _stageSwitch('qc', 'QC'),
                _stageSwitch('review', 'Review gate'),
                _stageSwitch('publish', 'Publish'),
                _stageSwitch('analytics', 'Analytics'),
              ],
            ),
            const SizedBox(height: 12),
            ExpansionTile(
              initiallyExpanded: true,
              tilePadding: EdgeInsets.zero,
              title: const Text('Research & ranking'),
              children: [
                TextField(
                  controller: _query,
                  decoration: const InputDecoration(
                    labelText: 'Research query',
                    helperText: 'Empty requires an existing completed search.',
                    border: OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 8),
                TextField(
                  controller: _rankingTitle,
                  decoration: const InputDecoration(
                    labelText: 'Ranking title',
                    border: OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 8),
                Row(
                  children: [
                    Expanded(
                      child: DropdownButtonFormField<String>(
                        key: ValueKey('workflow-format-$_format'),
                        initialValue: _format,
                        decoration: const InputDecoration(
                          labelText: 'Format',
                          border: OutlineInputBorder(),
                        ),
                        items: const [
                          DropdownMenuItem(value: 'top10', child: Text('Top 10')),
                          DropdownMenuItem(value: 'top5', child: Text('Top 5')),
                          DropdownMenuItem(value: 'top20', child: Text('Top 20')),
                          DropdownMenuItem(value: 'custom', child: Text('Custom')),
                          DropdownMenuItem(value: 'tier', child: Text('Tier list')),
                        ],
                        onChanged: (value) =>
                            setState(() => _format = value ?? 'top10'),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: DropdownButtonFormField<String>(
                        key: ValueKey('workflow-orientation-$_orientation'),
                        initialValue: _orientation,
                        decoration: const InputDecoration(
                          labelText: 'Aspect ratio',
                          border: OutlineInputBorder(),
                        ),
                        items: const [
                          DropdownMenuItem(
                            value: 'vertical',
                            child: Text('Vertical 9:16'),
                          ),
                          DropdownMenuItem(
                            value: 'landscape',
                            child: Text('Landscape 16:9'),
                          ),
                        ],
                        onChanged: (value) => setState(
                          () => _orientation = value ?? 'vertical',
                        ),
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 8),
                TextField(
                  controller: _criteria,
                  maxLines: 3,
                  decoration: const InputDecoration(
                    labelText: 'Criteria (one per line, Name=weight)',
                    border: OutlineInputBorder(),
                  ),
                ),
              ],
            ),
            ExpansionTile(
              tilePadding: EdgeInsets.zero,
              title: const Text('Production & publishing'),
              children: [
                DropdownButtonFormField<String>(
                  key: ValueKey('workflow-preset-$_contentPreset'),
                  initialValue: _contentPreset,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: 'Content preset',
                    border: OutlineInputBorder(),
                  ),
                  items: [
                    for (final entry in contentPresetLabels.entries)
                      DropdownMenuItem(
                        value: entry.key,
                        child: Text(entry.value),
                      ),
                  ],
                  onChanged: (value) => setState(
                    () => _contentPreset = value ?? 'general',
                  ),
                ),
                const SizedBox(height: 8),
                TextField(
                  controller: _publishTitle,
                  decoration: const InputDecoration(
                    labelText: 'YouTube title (empty uses ranking title)',
                    border: OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 8),
                TextField(
                  controller: _publishDescription,
                  maxLines: 3,
                  decoration: const InputDecoration(
                    labelText: 'YouTube description',
                    border: OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 8),
                TextField(
                  controller: _tags,
                  decoration: const InputDecoration(
                    labelText: 'Tags (comma separated)',
                    border: OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 8),
                Row(
                  children: [
                    Expanded(
                      child: DropdownButtonFormField<String>(
                        key: ValueKey('workflow-privacy-$_privacy'),
                        initialValue: _privacy,
                        decoration: const InputDecoration(
                          labelText: 'Privacy',
                          border: OutlineInputBorder(),
                        ),
                        items: const [
                          DropdownMenuItem(
                            value: 'private',
                            child: Text('Private'),
                          ),
                          DropdownMenuItem(
                            value: 'unlisted',
                            child: Text('Unlisted'),
                          ),
                          DropdownMenuItem(
                            value: 'public',
                            child: Text('Public'),
                          ),
                        ],
                        onChanged: (value) =>
                            setState(() => _privacy = value ?? 'private'),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: TextField(
                        controller: _category,
                        decoration: const InputDecoration(
                          labelText: 'YouTube category id',
                          border: OutlineInputBorder(),
                        ),
                      ),
                    ),
                  ],
                ),
              ],
            ),
            if (!_editingTemplate && widget.workflow == null) ...[
              const SizedBox(height: 8),
              CheckboxListTile(
                contentPadding: EdgeInsets.zero,
                value: _saveTemplate,
                onChanged: (value) =>
                    setState(() => _saveTemplate = value == true),
                title: const Text('Save these settings as a reusable template'),
              ),
              if (_saveTemplate)
                TextField(
                  controller: _templateName,
                  decoration: const InputDecoration(
                    labelText: 'New template name',
                    border: OutlineInputBorder(),
                  ),
                ),
            ],
            const SizedBox(height: 8),
            Text(
              'Credentials are never stored in templates. Research uses the '
              'provider keys already in Settings; publishing uses the existing '
              'DPAPI OAuth grant. A workflow cannot bypass Review & Approval.',
              style: Theme.of(context).textTheme.bodySmall,
            ),
          ],
        ),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('Cancel'),
        ),
        FilledButton(
          onPressed: _submit,
          child: Text(_editingTemplate ? 'Save template' : 'Create workflow'),
        ),
      ],
    );
  }

  Widget _stageSwitch(String stage, String label) {
    return SizedBox(
      width: 170,
      child: SwitchListTile(
        dense: true,
        contentPadding: EdgeInsets.zero,
        value: _enabled(stage),
        onChanged: (value) => _toggle(stage, value),
        title: Text(label),
      ),
    );
  }
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

class _StatusPill extends StatelessWidget {
  const _StatusPill({required this.status});

  final String status;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final color = switch (status) {
      'COMPLETED' => Colors.green.shade700,
      'FAILED' => scheme.error,
      'RUNNING' => scheme.primary,
      'WAITING_FOR_APPROVAL' => scheme.tertiary,
      'PAUSED' => scheme.secondary,
      'CANCELLED' => scheme.outline,
      _ => scheme.onSurfaceVariant,
    };
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.12),
        borderRadius: BorderRadius.circular(20),
      ),
      child: Text(
        status,
        style: TextStyle(
          color: color,
          fontSize: 11,
          fontWeight: FontWeight.w600,
        ),
      ),
    );
  }
}

Map<String, dynamic> _map(dynamic value) =>
    value is Map ? Map<String, dynamic>.from(value) : <String, dynamic>{};

Map<String, dynamic> _deepCopy(Map<String, dynamic> value) =>
    jsonDecode(jsonEncode(value)) as Map<String, dynamic>;

String _criteriaText(dynamic value) {
  if (value is! List) return 'Overall=1.0';
  return value
      .whereType<Map>()
      .map((item) => '${item['name'] ?? 'Criterion'}=${item['weight'] ?? 1.0}')
      .join('\n');
}

List<Map<String, dynamic>> _parseCriteria(String text) {
  final result = <Map<String, dynamic>>[];
  for (final line in text.split('\n')) {
    final trimmed = line.trim();
    if (trimmed.isEmpty) continue;
    final parts = trimmed.split('=');
    final name = parts.first.trim();
    if (name.isEmpty) continue;
    final weight = parts.length > 1 ? double.tryParse(parts[1].trim()) : 1.0;
    result.add({
      'name': name,
      'weight': weight == null || weight <= 0 ? 1.0 : weight,
      'description': '',
    });
  }
  if (result.isEmpty) {
    return [
      {'name': 'Overall', 'weight': 1.0, 'description': 'Overall judgment.'},
    ];
  }
  return result;
}
