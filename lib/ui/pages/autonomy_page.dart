import 'dart:async';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../models/autonomy_models.dart';
import '../../models/models.dart';
import '../../state/app_state.dart';
import '../widgets/common.dart';

/// Autonomous Creator: persisted goals, opportunities, execution, canonical
/// approval and real analytics learning. Every value shown comes from the
/// engine; progress is the workflow's completed-stage count.
class AutonomyPage extends StatefulWidget {
  const AutonomyPage({super.key});

  @override
  State<AutonomyPage> createState() => _AutonomyPageState();
}

class _AutonomyPageState extends State<AutonomyPage> {
  String _projectId = '';
  Timer? _poll;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _load());
    _poll = Timer.periodic(const Duration(seconds: 6), (_) {
      if (!mounted) return;
      final state = context.read<AppState>();
      if (state.autonomyDashboard?.plans.any((plan) => plan.isActive) ??
          false) {
        state.refreshAutonomy(projectId: _projectId);
      }
    });
  }

  Future<void> _load() async {
    final state = context.read<AppState>();
    await state.refreshProjects();
    if (_projectId.isEmpty && state.projects.isNotEmpty) {
      _projectId = state.projects.first.id;
    }
    await state.refreshAutonomy(projectId: _projectId);
  }

  void _selectProject(String? id) {
    if (id == null) return;
    setState(() => _projectId = id);
    context.read<AppState>().refreshAutonomy(projectId: id);
  }

  Future<void> _createPlan() async {
    final state = context.read<AppState>();
    final dashboard = state.autonomyDashboard;
    if (_projectId.isEmpty) {
      state.setError('Create a project before planning.');
      return;
    }
    final query = TextEditingController(
      text: dashboard?.goals.niche ?? '',
    );
    final value = await showDialog<String>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Plan autonomous content'),
        content: SizedBox(
          width: 520,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                'NoClip will use the configured research provider. It will not '
                'invent sources, scores or media.',
              ),
              const SizedBox(height: 12),
              TextField(
                controller: query,
                autofocus: true,
                maxLength: 400,
                decoration: const InputDecoration(
                  labelText: 'Research query',
                  border: OutlineInputBorder(),
                ),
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
            onPressed: () => Navigator.pop(context, query.text.trim()),
            child: const Text('Create plan'),
          ),
        ],
      ),
    );
    query.dispose();
    if (value == null || value.isEmpty) return;
    final id = await state.createAutonomyPlan(
      projectId: _projectId,
      query: value,
    );
    if (id != null && mounted) {
      context.read<AppState>().setNotice(
            'Plan created. Inspect its opportunities and controls below.',
          );
    }
  }

  Future<void> _editGoals() async {
    final state = context.read<AppState>();
    final goals = state.autonomyDashboard?.goals;
    final levels = state.autonomyDashboard?.levels ?? const <AutonomyLevel>[];
    if (goals == null) return;
    final result = await showDialog<Map<String, dynamic>>(
      context: context,
      barrierDismissible: false,
      builder: (_) => _GoalsDialog(goals: goals, levels: levels),
    );
    if (result == null) return;
    await state.saveAutonomyGoals(result);
  }

  @override
  void dispose() {
    _poll?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final dashboard = state.autonomyDashboard;
    final projects = state.projects;
    return Scaffold(
      appBar: AppBar(
        title: const Text('Autonomous Creator'),
        actions: [
          IconButton(
            tooltip: 'Refresh',
            onPressed: _load,
            icon: const Icon(Icons.refresh),
          ),
        ],
      ),
      floatingActionButton: FloatingActionButton.extended(
        onPressed: state.busyAutonomy ? null : _createPlan,
        icon: const Icon(Icons.auto_awesome),
        label: const Text('Create plan'),
      ),
      body: RefreshIndicator(
        onRefresh: _load,
        child: dashboard == null
            ? const Center(child: CircularProgressIndicator())
            : ListView(
                padding: const EdgeInsets.fromLTRB(16, 16, 16, 96),
                children: [
                  _Header(
                    dashboard: dashboard,
                    projects: projects,
                    projectId: _projectId,
                    onProject: _selectProject,
                    onEditGoals: _editGoals,
                    busy: state.busyAutonomy,
                  ),
                  const SizedBox(height: 12),
                  _Summary(dashboard: dashboard),
                  const SizedBox(height: 12),
                  _Profile(dashboard: dashboard, onEdit: _editGoals),
                  const SizedBox(height: 12),
                  _Approvals(
                    dashboard: dashboard,
                    busy: state.busyAutonomy,
                    onReview: (id, decision) => state.reviewAutonomyPlan(
                      id,
                      decision: decision,
                      reviewer: 'user',
                      note: 'Decision from Autonomous Creator approval center.',
                    ),
                  ),
                  const SizedBox(height: 12),
                  _Opportunities(dashboard: dashboard),
                  const SizedBox(height: 12),
                  _Plans(
                    dashboard: dashboard,
                    projectId: _projectId,
                    busy: state.busyAutonomy,
                    onPlanApproval: (id) => state.autonomyPlanAction(
                      'autonomy.plan.approve',
                      id,
                      extra: {'reviewer': 'user'},
                      success: 'Autonomous plan approved.',
                    ),
                    onPause: (id) => state.autonomyPlanAction(
                      'autonomy.plan.pause',
                      id,
                      success: 'Autonomous plan paused.',
                    ),
                    onResume: (id) => state.autonomyPlanAction(
                      'autonomy.plan.resume',
                      id,
                      success: 'Autonomous plan resumed.',
                    ),
                    onCancel: (id) => state.autonomyPlanAction(
                      'autonomy.plan.cancel',
                      id,
                      success: 'Autonomous plan cancelled.',
                    ),
                    onRun: (id) => state.autonomyPlanAction(
                      'autonomy.plan.run',
                      id,
                      success: 'Autonomous plan started.',
                    ),
                    onReview: (id, decision) => state.reviewAutonomyPlan(
                      id,
                      decision: decision,
                      reviewer: 'user',
                      note: 'Decision from Autonomous Creator approval center.',
                    ),
                  ),
                  const SizedBox(height: 12),
                  _Learning(dashboard: dashboard),
                  const SizedBox(height: 12),
                  _Activity(dashboard: dashboard),
                ],
              ),
      ),
    );
  }
}

class _Header extends StatelessWidget {
  const _Header({
    required this.dashboard,
    required this.projects,
    required this.projectId,
    required this.onProject,
    required this.onEditGoals,
    required this.busy,
  });

  final AutonomyDashboard dashboard;
  final List<ProjectSummary> projects;
  final String projectId;
  final ValueChanged<String?> onProject;
  final VoidCallback onEditGoals;
  final bool busy;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Wrap(
          spacing: 16,
          runSpacing: 12,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            CircleAvatar(
              backgroundColor: scheme.primaryContainer,
              child: Icon(Icons.auto_awesome, color: scheme.onPrimaryContainer),
            ),
            SizedBox(
              width: 330,
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text('Creator goals → opportunity → execution',
                      style: Theme.of(context).textTheme.titleLarge),
                  const SizedBox(height: 4),
                  Text(
                    'Level ${dashboard.level.value}: ${dashboard.level.name}. '
                    '${dashboard.level.description}',
                    style: Theme.of(context).textTheme.bodyMedium,
                  ),
                ],
              ),
            ),
            SizedBox(
              width: 260,
              child: DropdownButtonFormField<String>(
                key: ValueKey('autonomy-project-$projectId'),
                initialValue: projectId.isEmpty ? null : projectId,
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
                onChanged: busy ? null : onProject,
              ),
            ),
            OutlinedButton.icon(
              onPressed: busy ? null : onEditGoals,
              icon: const Icon(Icons.tune),
              label: const Text('Edit goals'),
            ),
          ],
        ),
      ),
    );
  }
}

class _Summary extends StatelessWidget {
  const _Summary({required this.dashboard});
  final AutonomyDashboard dashboard;

  @override
  Widget build(BuildContext context) {
    final values = [
      ('Proposed', dashboard.count('PROPOSED'), Icons.lightbulb_outline),
      ('Running', dashboard.count('RUNNING'), Icons.play_circle_outline),
      ('Awaiting approval', dashboard.count('WAITING_FOR_APPROVAL'),
          Icons.fact_check_outlined),
      ('Failed', dashboard.count('FAILED'), Icons.error_outline),
      ('Completed', dashboard.count('COMPLETED'), Icons.check_circle_outline),
    ];
    return Wrap(
      spacing: 8,
      runSpacing: 8,
      children: [
        for (final value in values)
          SizedBox(
            width: 180,
            child: Card(
              child: ListTile(
                leading: Icon(value.$3),
                title: Text('${value.$2}'),
                subtitle: Text(value.$1),
              ),
            ),
          ),
      ],
    );
  }
}

class _Profile extends StatelessWidget {
  const _Profile({required this.dashboard, required this.onEdit});
  final AutonomyDashboard dashboard;
  final VoidCallback onEdit;

  @override
  Widget build(BuildContext context) {
    final goals = dashboard.goals;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text('Creator profile',
                      style: Theme.of(context).textTheme.titleMedium),
                ),
                TextButton.icon(
                  onPressed: onEdit,
                  icon: const Icon(Icons.edit_outlined),
                  label: const Text('Edit goals'),
                ),
              ],
            ),
            Wrap(
              spacing: 18,
              runSpacing: 8,
              children: [
                _Fact('Niche', goals.niche.isEmpty ? 'Not set' : goals.niche),
                _Fact('Audience',
                    goals.audience.isEmpty ? 'Not set' : goals.audience),
                _Fact('Language', goals.language),
                _Fact('Formats',
                    goals.formats.isEmpty ? 'Not set' : goals.formats.join(', ')),
                _Fact('Duration', '${goals.preferredDurationS}s'),
                _Fact('Frequency', goals.publishingFrequency),
                _Fact('Platforms',
                    goals.platforms.isEmpty ? 'Not set' : goals.platforms.join(', ')),
                _Fact('Tone', goals.tone),
                _Fact('Priority topics',
                    goals.prioritize.isEmpty ? 'Not set' : goals.prioritize.join(', ')),
                _Fact('Avoid',
                    goals.avoid.isEmpty ? 'None' : goals.avoid.join(', ')),
                _Fact('Quality', goals.qualityRequirements.isEmpty
                    ? 'Not set'
                    : goals.qualityRequirements),
                _Fact('Publishing',
                    goals.publishAfterApproval
                        ? 'Publish after canonical approval'
                        : 'Stop before publishing'),
              ],
            ),
          ],
        ),
      ),
    );
  }
}

class _Fact extends StatelessWidget {
  const _Fact(this.label, this.value);
  final String label;
  final String value;

  @override
  Widget build(BuildContext context) => SizedBox(
        width: 220,
        child: RichText(
          text: TextSpan(
            style: DefaultTextStyle.of(context).style,
            children: [
              TextSpan(
                text: '$label: ',
                style: const TextStyle(fontWeight: FontWeight.w600),
              ),
              TextSpan(text: value),
            ],
          ),
        ),
      );
}

class _Approvals extends StatelessWidget {
  const _Approvals({
    required this.dashboard,
    required this.busy,
    required this.onReview,
  });

  final AutonomyDashboard dashboard;
  final bool busy;
  final Future<bool> Function(String id, String decision) onReview;

  @override
  Widget build(BuildContext context) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('Approval center',
                style: Theme.of(context).textTheme.titleMedium),
            const SizedBox(height: 4),
            const Text(
              'Only the canonical review store can approve content. This page '
              'records the same decision; it is not a parallel approval.',
            ),
            const SizedBox(height: 8),
            if (dashboard.approvals.isEmpty)
              const Text('No rendered content is awaiting approval.')
            else
              for (final approval in dashboard.approvals)
                ListTile(
                  key: ValueKey('autonomy-approval-${approval.planId}'),
                  contentPadding: EdgeInsets.zero,
                  leading: const Icon(Icons.fact_check_outlined),
                  title: Text(approval.name),
                  subtitle: Text(
                    'Review: ${approval.reviewStatus} · '
                    'render: ${approval.renderId.isEmpty ? 'not available' : approval.renderId} · '
                    'stage: ${approval.stage}',
                  ),
                  trailing: Wrap(
                    spacing: 4,
                    children: [
                      FilledButton(
                        onPressed: busy
                            ? null
                            : () => onReview(approval.planId, 'approved'),
                        child: const Text('Approve'),
                      ),
                      OutlinedButton(
                        onPressed: busy
                            ? null
                            : () => onReview(approval.planId, 'rejected'),
                        child: const Text('Reject'),
                      ),
                    ],
                  ),
                ),
          ],
        ),
      ),
    );
  }
}

class _Opportunities extends StatelessWidget {
  const _Opportunities({required this.dashboard});
  final AutonomyDashboard dashboard;

  @override
  Widget build(BuildContext context) {
    final items = dashboard.opportunities.take(6).toList();
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('Opportunity center',
                style: Theme.of(context).textTheme.titleMedium),
            const SizedBox(height: 4),
            Text(
              'Scores are deterministic planner heuristics over persisted '
              'provider results, saved sources, project media and optional '
              'analytics. They are not predictions.',
              style: Theme.of(context).textTheme.bodySmall,
            ),
            const SizedBox(height: 8),
            if (items.isEmpty)
              const EmptyState(
                icon: Icons.travel_explore,
                title: 'No opportunities yet',
                message: 'Create a plan to run the configured research provider.',
              )
            else
              for (final item in items)
                ExpansionTile(
                  key: ValueKey('autonomy-opportunity-${item.id}'),
                  tilePadding: EdgeInsets.zero,
                  title: Text(item.name),
                  subtitle: Text(
                    '${item.score.toStringAsFixed(1)}/10 opportunity · '
                    '${(item.confidence * 100).round()}% confidence · '
                    '${item.eligible ? 'eligible' : 'not eligible'}',
                  ),
                  children: [
                    Align(
                      alignment: Alignment.centerLeft,
                      child: Padding(
                        padding: const EdgeInsets.only(bottom: 10),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(item.reason),
                            const SizedBox(height: 6),
                            for (final entry in item.components.entries)
                              Padding(
                                padding: const EdgeInsets.only(bottom: 3),
                                child: Text(
                                  '${entry.key}: '
                                  '${entry.value.value?.toStringAsFixed(1) ?? 'unavailable'}/10 — '
                                  '${entry.value.basis}',
                                ),
                              ),
                            Text('Sources: ${item.sourceIds.length} · '
                                'evidence: ${item.evidenceIds.length}'),
                          ],
                        ),
                      ),
                    ),
                  ],
                ),
          ],
        ),
      ),
    );
  }
}

class _Plans extends StatelessWidget {
  const _Plans({
    required this.dashboard,
    required this.projectId,
    required this.busy,
    required this.onPlanApproval,
    required this.onPause,
    required this.onResume,
    required this.onCancel,
    required this.onRun,
    required this.onReview,
  });

  final AutonomyDashboard dashboard;
  final String projectId;
  final bool busy;
  final Future<bool> Function(String id) onPlanApproval;
  final Future<bool> Function(String id) onPause;
  final Future<bool> Function(String id) onResume;
  final Future<bool> Function(String id) onCancel;
  final Future<bool> Function(String id) onRun;
  final Future<bool> Function(String id, String decision) onReview;

  @override
  Widget build(BuildContext context) {
    final plans = dashboard.plans;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('Autonomous execution',
                style: Theme.of(context).textTheme.titleMedium),
            const SizedBox(height: 8),
            if (plans.isEmpty)
              const EmptyState(
                icon: Icons.account_tree_outlined,
                title: 'No autonomous plans',
                message: 'Set creator goals, then create a plan for this project.',
              )
            else
              for (final plan in plans)
                Card(
                  key: ValueKey('autonomy-plan-${plan.id}'),
                  child: Padding(
                    padding: const EdgeInsets.all(12),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Wrap(
                          spacing: 8,
                          runSpacing: 6,
                          crossAxisAlignment: WrapCrossAlignment.center,
                          children: [
                            Text(plan.name,
                                style: Theme.of(context).textTheme.titleSmall),
                            Chip(label: Text(plan.status)),
                            Chip(
                              label: Text(
                                '${plan.autonomyName} · L${plan.autonomyLevel}',
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 6),
                        Text('Research: ${plan.query.isEmpty ? 'not set' : plan.query}'),
                        if (plan.workflowStatus.isNotEmpty)
                          Text('Workflow: ${plan.workflowStatus} · '
                              '${plan.currentStage.isEmpty ? 'no current stage' : plan.currentStage} · '
                              '${plan.progressPercent.toStringAsFixed(0)}% of stages'),
                        if (plan.errorMessage.isNotEmpty)
                          Text(
                            plan.errorMessage,
                            style: TextStyle(
                                color: Theme.of(context).colorScheme.error),
                          ),
                        if (plan.corrections.isNotEmpty)
                          Text('Safe retries: ${plan.corrections.length}'),
                        const SizedBox(height: 6),
                        Wrap(
                          spacing: 8,
                          children: [
                            if (plan.status == 'PROPOSED' && plan.workflowId.isEmpty)
                              FilledButton(
                                onPressed: busy ? null : () => onRun(plan.id),
                                child: const Text('Run now'),
                              ),
                            if (plan.needsPlanApproval)
                              FilledButton(
                                onPressed:
                                    busy ? null : () => onPlanApproval(plan.id),
                                child: const Text('Approve plan'),
                              ),
                            if (plan.needsContentApproval) ...[
                              FilledButton(
                                onPressed:
                                    busy ? null : () => onReview(plan.id, 'approved'),
                                child: const Text('Approve content'),
                              ),
                              OutlinedButton(
                                onPressed: busy
                                    ? null
                                    : () => onReview(plan.id, 'rejected'),
                                child: const Text('Reject'),
                              ),
                            ],
                            if (plan.canPause)
                              OutlinedButton(
                                onPressed: busy ? null : () => onPause(plan.id),
                                child: const Text('Pause'),
                              ),
                            if (plan.canResume ||
                                (plan.status == 'FAILED' &&
                                    plan.error?['retry_safe'] == true))
                              OutlinedButton(
                                onPressed: busy ? null : () => onResume(plan.id),
                                child: const Text('Retry / resume'),
                              ),
                            if (plan.canCancel)
                              TextButton(
                                onPressed: busy ? null : () => onCancel(plan.id),
                                child: const Text('Cancel'),
                              ),
                          ],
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
}

class _Learning extends StatelessWidget {
  const _Learning({required this.dashboard});
  final AutonomyDashboard dashboard;

  @override
  Widget build(BuildContext context) {
    final learning = dashboard.learning;
    final topics = ((learning['topics'] as List?) ?? const [])
        .whereType<Map>()
        .map((item) => Map<String, dynamic>.from(item))
        .toList();
    final recommendations = ((learning['recommendations'] as List?) ?? const [])
        .map((item) => item.toString())
        .toList();
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('Learning center',
                style: Theme.of(context).textTheme.titleMedium),
            const SizedBox(height: 4),
            Text(dashboard.learningAvailable
                ? 'Observed analytics are available. Recommendations are '
                    'deterministic interpretations, not ML predictions.'
                : (learning['reason']?.toString() ??
                    'Analytics are unavailable; no performance data was invented.')),
            if (topics.isNotEmpty) ...[
              const SizedBox(height: 8),
              for (final topic in topics.take(5))
                Text('Observed: ${topic['label']} — '
                    '${topic['views']} views · ${topic['videos']} video(s)'),
            ],
            if (recommendations.isNotEmpty) ...[
              const SizedBox(height: 8),
              for (final item in recommendations) Text('Recommendation: $item'),
            ],
          ],
        ),
      ),
    );
  }
}

class _Activity extends StatelessWidget {
  const _Activity({required this.dashboard});
  final AutonomyDashboard dashboard;

  @override
  Widget build(BuildContext context) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('Activity history',
                style: Theme.of(context).textTheme.titleMedium),
            const SizedBox(height: 8),
            if (dashboard.activity.isEmpty)
              const Text('No autonomous activity recorded yet.')
            else
              for (final item in dashboard.activity.take(12))
                Padding(
                  padding: const EdgeInsets.only(bottom: 5),
                  child: Text(
                    '${item['at'] ?? ''} · ${item['type'] ?? 'activity'} · '
                    '${item['message'] ?? ''}',
                  ),
                ),
          ],
        ),
      ),
    );
  }
}

class _GoalsDialog extends StatefulWidget {
  const _GoalsDialog({required this.goals, required this.levels});
  final AutonomyGoal goals;
  final List<AutonomyLevel> levels;

  @override
  State<_GoalsDialog> createState() => _GoalsDialogState();
}

class _GoalsDialogState extends State<_GoalsDialog> {
  late final TextEditingController _niche;
  late final TextEditingController _audience;
  late final TextEditingController _language;
  late final TextEditingController _formats;
  late final TextEditingController _duration;
  late final TextEditingController _frequency;
  late final TextEditingController _platforms;
  late final TextEditingController _tone;
  late final TextEditingController _priority;
  late final TextEditingController _avoid;
  late final TextEditingController _quality;
  late final TextEditingController _minSources;
  late final TextEditingController _maxRetries;
  late final TextEditingController _dailyResearch;
  late final TextEditingController _dailyProduction;
  late final TextEditingController _concurrent;
  late int _level;
  late bool _allowRendering;
  late bool _requireVerified;
  late bool _autoRetry;
  late bool _enabled;
  late bool _publishAfterApproval;

  @override
  void initState() {
    super.initState();
    final goals = widget.goals;
    _niche = TextEditingController(text: goals.niche);
    _audience = TextEditingController(text: goals.audience);
    _language = TextEditingController(text: goals.language);
    _formats = TextEditingController(text: goals.formats.join(', '));
    _duration = TextEditingController(text: '${goals.preferredDurationS}');
    _frequency = TextEditingController(text: goals.publishingFrequency);
    _platforms = TextEditingController(text: goals.platforms.join(', '));
    _tone = TextEditingController(text: goals.tone);
    _priority = TextEditingController(text: goals.prioritize.join(', '));
    _avoid = TextEditingController(text: goals.avoid.join(', '));
    _quality = TextEditingController(text: goals.qualityRequirements);
    _minSources = TextEditingController(text: '${goals.minSources}');
    _maxRetries = TextEditingController(text: '${goals.maxRetries}');
    _dailyResearch = TextEditingController(text: '${goals.dailyResearchLimit}');
    _dailyProduction =
        TextEditingController(text: '${goals.dailyProductionLimit}');
    _concurrent = TextEditingController(text: '${goals.maxConcurrentJobs}');
    _level = goals.autonomyLevel;
    _allowRendering = goals.allowRendering;
    _requireVerified = goals.requireVerifiedClaims;
    _autoRetry = goals.autoRetrySafe;
    _enabled = goals.enabled;
    _publishAfterApproval = goals.publishAfterApproval;
  }

  @override
  void dispose() {
    for (final controller in [
      _niche, _audience, _language, _formats, _duration, _frequency,
      _platforms, _tone, _priority, _avoid, _quality, _minSources,
      _maxRetries, _dailyResearch, _dailyProduction, _concurrent,
    ]) {
      controller.dispose();
    }
    super.dispose();
  }

  List<String> _list(TextEditingController controller) => controller.text
      .split(',')
      .map((item) => item.trim())
      .where((item) => item.isNotEmpty)
      .toList();

  int _number(TextEditingController controller, int fallback) =>
      int.tryParse(controller.text.trim()) ?? fallback;

  void _save() {
    Navigator.pop(context, {
      'enabled': _enabled,
      'niche': _niche.text.trim(),
      'audience': _audience.text.trim(),
      'language': _language.text.trim(),
      'formats': _list(_formats),
      'preferred_duration_s': _number(_duration, 60),
      'publishing_frequency': _frequency.text.trim(),
      'platforms': _list(_platforms),
      'tone': _tone.text.trim(),
      'prioritize': _list(_priority),
      'avoid': _list(_avoid),
      'quality_requirements': _quality.text.trim(),
      'publish_after_approval': _publishAfterApproval,
      'autonomy_level': _level,
      'research_requirements': {
        'min_sources': _number(_minSources, 1),
        'min_evidence': widget.goals.minEvidence,
        'require_verified_claims': _requireVerified,
      },
      'resources': {
        'allow_rendering': _allowRendering,
        'max_concurrent_jobs': _number(_concurrent, 1),
      },
      'policy': {
        'max_retries': _number(_maxRetries, 1),
        'daily_research_limit': _number(_dailyResearch, 3),
        'daily_production_limit': _number(_dailyProduction, 2),
        'max_concurrent_jobs': _number(_concurrent, 1),
        'auto_retry_safe': _autoRetry,
        'publishing_authorization': 'canonical',
      },
    });
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: const Text('Creator goals'),
      content: SizedBox(
        width: 720,
        height: 620,
        child: ListView(
          children: [
            _field(_niche, 'Niche'),
            _field(_audience, 'Target audience'),
            _field(_language, 'Language'),
            _field(_formats, 'Content formats (comma separated)'),
            _field(_duration, 'Preferred duration (seconds)'),
            _field(_frequency, 'Publishing frequency'),
            _field(_platforms, 'Target platforms (comma separated)'),
            _field(_tone, 'Content tone'),
            _field(_priority, 'Prioritize topics (comma separated)'),
            _field(_avoid, 'Topics to avoid (comma separated)'),
            _field(_quality, 'Quality requirements'),
            const Divider(),
            DropdownButtonFormField<int>(
              initialValue: _level,
              decoration: const InputDecoration(
                labelText: 'Autonomy level',
                border: OutlineInputBorder(),
              ),
              items: [
                for (final level in widget.levels)
                  DropdownMenuItem(
                    value: level.value,
                    child: Text('Level ${level.value} — ${level.name}'),
                  ),
              ],
              onChanged: (value) => setState(() => _level = value ?? _level),
            ),
            const SizedBox(height: 6),
            Text(
              widget.levels
                      .where((level) => level.value == _level)
                      .map((level) => level.description)
                      .firstOrNull ??
                  '',
              style: Theme.of(context).textTheme.bodySmall,
            ),
            const SizedBox(height: 10),
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text('Allow rendering'),
              value: _allowRendering,
              onChanged: (value) => setState(() => _allowRendering = value),
            ),
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text('Require verified claims'),
              value: _requireVerified,
              onChanged: (value) => setState(() => _requireVerified = value),
            ),
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text('Automatically retry safe failures'),
              value: _autoRetry,
              onChanged: (value) => setState(() => _autoRetry = value),
            ),
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text('Autonomous planning enabled'),
              value: _enabled,
              onChanged: (value) => setState(() => _enabled = value),
            ),
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text('Publish after canonical approval'),
              subtitle: const Text(
                'Off by default. Even when on, the workflow cannot publish '
                'without a canonical approval.',
              ),
              value: _publishAfterApproval,
              onChanged: (value) =>
                  setState(() => _publishAfterApproval = value),
            ),
            const Divider(),
            _field(_minSources, 'Minimum research sources', number: true),
            _field(_maxRetries, 'Maximum safe retries', number: true),
            _field(_dailyResearch, 'Daily research limit', number: true),
            _field(_dailyProduction, 'Daily production limit', number: true),
            _field(_concurrent, 'Maximum concurrent autonomous jobs', number: true),
            const SizedBox(height: 8),
            Text(
              'Publishing can only occur after canonical approval. If '
              'publish-after-approval is enabled in the saved goal payload, the '
              'workflow still stops at Review & Approval.',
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
        FilledButton(onPressed: _save, child: const Text('Save goals')),
      ],
    );
  }

  Widget _field(TextEditingController controller, String label,
          {bool number = false}) =>
      Padding(
        padding: const EdgeInsets.only(bottom: 10),
        child: TextField(
          controller: controller,
          keyboardType: number ? TextInputType.number : TextInputType.text,
          decoration: InputDecoration(
            labelText: label,
            border: const OutlineInputBorder(),
          ),
        ),
      );
}
