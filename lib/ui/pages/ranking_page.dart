import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../models/models.dart';
import '../../state/app_state.dart';
import '../widgets/common.dart';

/// RANKING STUDIO — researched topic -> candidates -> order -> script ->
/// production plan -> render -> review -> publish.
///
/// Everything shown here comes from the engine's persisted ranking document.
/// There are no optimistic checkmarks: the step strip reads real fields, and
/// a step only looks complete when its stored data exists.
class RankingPage extends StatefulWidget {
  const RankingPage({super.key});

  @override
  State<RankingPage> createState() => _RankingPageState();
}

class _RankingPageState extends State<RankingPage> {
  String? _projectId;
  String? _rankingId;
  bool _busy = false;
  bool _initialised = false;
  String? _handledJob;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_initialised) return;
    _initialised = true;
    final state = context.read<AppState>();
    if (state.projects.isNotEmpty) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (!mounted) return;
        _selectProject(state.projects.first.id);
      });
    }
  }

  Future<void> _selectProject(String projectId) async {
    setState(() {
      _projectId = projectId;
      _rankingId = null;
    });
    final state = context.read<AppState>();
    await Future.wait([
      state.loadRankings(projectId),
      state.loadResearch(projectId),
      state.loadAssets(projectId),
    ]);
  }

  Future<void> _selectRanking(String rankingId) async {
    final projectId = _projectId;
    if (projectId == null) return;
    setState(() => _rankingId = rankingId);
    await context.read<AppState>().loadRanking(projectId, rankingId);
  }

  Future<void> _run(Future<bool> Function() action, String success) async {
    setState(() => _busy = true);
    final ok = await action();
    if (!mounted) return;
    setState(() => _busy = false);
    if (ok) {
      context.read<AppState>().setNotice(success);
    }
  }

  void _handleRenderJob(AppState state, RankingsView view) {
    final projectId = _projectId;
    final rankingId = _rankingId;
    if (projectId == null || rankingId == null) return;
    final job = state.activeJobForProject(projectId, 'ranking_render');
    if (job != null) return;
    final finished = state.jobs.values
        .where((j) =>
            j.projectId == projectId &&
            j.type == 'ranking_render' &&
            !j.isActive)
        .toList();
    if (finished.isEmpty) return;
    finished.sort((a, b) => b.id.compareTo(a.id));
    final latest = finished.first;
    if (_handledJob == latest.id) return;
    _handledJob = latest.id;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      context.read<AppState>().loadRanking(projectId, rankingId);
      context.read<AppState>().loadRankings(projectId);
      context.read<AppState>().loadAssets(projectId);
      context.read<AppState>().loadRenders(projectId);
    });
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    // A tab can mount before the project list has finished loading; adopt the
    // first project then, instead of staying on the empty state forever.
    if (_projectId == null && state.projects.isNotEmpty) {
      final first = state.projects.first.id;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted && _projectId == null) _selectProject(first);
      });
    }
    final projectId = _projectId;
    final ranking = projectId == null || _rankingId == null
        ? null
        : state.rankingFor(projectId, _rankingId!);
    if (ranking != null) _handleRenderJob(state, RankingsView(state, ranking));
    final project = projectId == null
        ? null
        : state.projects.where((p) => p.id == projectId).firstOrNull;
    return ListView(
      key: const Key('page-ranking'),
      padding: const EdgeInsets.all(16),
      children: [
        _header(context, state, project),
        const SizedBox(height: 12),
        if (projectId == null)
          const Card(
            child: Padding(
              padding: EdgeInsets.all(24),
              child: Column(children: [
                Icon(Icons.leaderboard_outlined, size: 32),
                SizedBox(height: 8),
                Text('Ranking Studio'),
                SizedBox(height: 4),
                Text(
                  'Create a project first. A ranking always belongs to a '
                  'project, its research and its assets.',
                  textAlign: TextAlign.center,
                ),
              ]),
            ),
          )
        else ...[
          if (state.rankingSummaries[projectId] == null)
            const Center(child: Padding(
              padding: EdgeInsets.all(24),
              child: CircularProgressIndicator(),
            ))
          else
            _rankingsCard(context, state, projectId),
          if (ranking != null) ...[
            const SizedBox(height: 12),
            _steps(context, ranking),
            const SizedBox(height: 12),
            _validationBanner(context, ranking),
            const SizedBox(height: 12),
            _setupCard(context, state, ranking),
            const SizedBox(height: 12),
            _candidatesCard(context, state, ranking),
            const SizedBox(height: 12),
            _orderCard(context, state, ranking),
            const SizedBox(height: 12),
            _scriptCard(context, state, ranking),
            const SizedBox(height: 12),
            _planCard(context, state, ranking),
            const SizedBox(height: 12),
            _renderCard(context, state, ranking),
            const SizedBox(height: 12),
            _reviewCard(context, state, ranking),
          ],
        ],
      ],
    );
  }

  // ----------------------------------------------------------------- header
  Widget _header(BuildContext context, AppState state, ProjectSummary? project) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Icon(Icons.leaderboard,
                    color: Theme.of(context).colorScheme.primary),
                const SizedBox(width: 8),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text('Ranking Studio',
                          style: Theme.of(context).textTheme.titleLarge),
                      Text(
                        'Research → candidates → ranking → script → '
                        'production → render → review → publish',
                        style: Theme.of(context).textTheme.bodySmall,
                      ),
                    ],
                  ),
                ),
                if (_busy)
                  const Padding(
                    padding: EdgeInsets.only(right: 8),
                    child: SizedBox(
                        width: 16,
                        height: 16,
                        child: CircularProgressIndicator(strokeWidth: 2)),
                  ),
                OutlinedButton.icon(
                  key: const Key('rankingNewButton'),
                  onPressed: _projectId == null
                      ? null
                      : () => _createRankingDialog(context, state, _projectId!),
                  icon: const Icon(Icons.add, size: 16),
                  label: const Text('New ranking'),
                ),
              ],
            ),
            const SizedBox(height: 12),
            Row(
              children: [
                Expanded(
                  child: DropdownButtonFormField<String>(
                    key: const Key('rankingProjectPicker'),
                    initialValue: _projectId,
                    isExpanded: true,
                    decoration: const InputDecoration(
                      labelText: 'Project',
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                    items: [
                      for (final item in state.projects)
                        DropdownMenuItem(
                          value: item.id,
                          child: Text(item.name, overflow: TextOverflow.ellipsis),
                        ),
                    ],
                    onChanged: (value) {
                      if (value == null) return;
                      _selectProject(value);
                    },
                  ),
                ),
                const SizedBox(width: 12),
                if (project != null)
                  Expanded(
                    child: Text(
                      project.hasSource
                          ? 'Source media ready for the visual track.'
                          : 'No source media: the production plan will mark '
                              'visuals as required input.',
                      style: Theme.of(context).textTheme.bodySmall,
                    ),
                  ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  // ------------------------------------------------------------------- list
  Widget _rankingsCard(BuildContext context, AppState state, String projectId) {
    final rankings = state.rankingSummaries[projectId] ?? const [];
    return InfoCard(
      title: 'Rankings in this project',
      icon: Icons.list_alt,
      actions: [
        IconButton(
          tooltip: 'Refresh rankings',
          onPressed: () => state.loadRankings(projectId),
          icon: const Icon(Icons.refresh, size: 18),
        ),
      ],
      child: rankings.isEmpty
          ? const Text(
              'No rankings yet. Create one from a researched topic; nothing '
              'is generated until you ask for it.')
          : Column(
              children: [
                for (final ranking in rankings)
                  ListTile(
                    key: Key('rankingRow_${ranking.id}'),
                    dense: true,
                    contentPadding: EdgeInsets.zero,
                    selected: ranking.id == _rankingId,
                    leading: Icon(ranking.format == 'tier'
                        ? Icons.view_agenda_outlined
                        : Icons.format_list_numbered),
                    title: Text(ranking.title),
                    subtitle: Text(
                        '${ranking.stageLabel} · ${ranking.candidates} '
                        'candidate(s) · ${ranking.order}/${ranking.entryCount} '
                        'ranked · ${ranking.orientation}'),
                    trailing: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        IconButton(
                          tooltip: 'Open ranking',
                          onPressed: () => _selectRanking(ranking.id),
                          icon: const Icon(Icons.chevron_right),
                        ),
                        IconButton(
                          tooltip: 'Delete ranking',
                          onPressed: () async {
                            final confirmed = await _confirm(
                              context,
                              'Delete ranking?',
                              '“${ranking.title}” is removed from this project. '
                                  'Rendered files and review records are kept.',
                            );
                            if (confirmed) {
                              await state.deleteRanking(projectId, ranking.id);
                              if (_rankingId == ranking.id && mounted) {
                                setState(() => _rankingId = null);
                              }
                            }
                          },
                          icon: const Icon(Icons.delete_outline, size: 18),
                        ),
                      ],
                    ),
                    onTap: () => _selectRanking(ranking.id),
                  ),
              ],
            ),
    );
  }

  // ------------------------------------------------------------------ steps
  Widget _steps(BuildContext context, RankingDetail ranking) {
    final steps = <(String, bool)>[
      ('Research', ranking.topicId.isNotEmpty),
      ('Candidates', ranking.candidates.isNotEmpty),
      ('Order', ranking.order.isNotEmpty),
      ('Script', ranking.scriptGenerated),
      ('Plan', ranking.planGenerated),
      ('Rendered', ranking.rendered),
      ('Approved', ranking.reviewStatus == 'approved'),
    ];
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            for (final (index, item) in steps.indexed)
              Chip(
                avatar: Icon(
                  item.$2 ? Icons.check_circle : Icons.radio_button_unchecked,
                  size: 16,
                  color: item.$2
                      ? Colors.green
                      : Theme.of(context).colorScheme.outline,
                ),
                label: Text('${index + 1}. ${item.$1}'),
                visualDensity: VisualDensity.compact,
              ),
          ],
        ),
      ),
    );
  }

  Widget _validationBanner(BuildContext context, RankingDetail ranking) {
    final errors = ranking.validationErrors;
    final warnings = ranking.validationWarnings;
    if (errors.isEmpty && warnings.isEmpty) {
      return Card(
        color: Colors.green.withValues(alpha: 0.08),
        child: const Padding(
          padding: EdgeInsets.all(12),
          child: Row(children: [
            Icon(Icons.verified_outlined, size: 18, color: Colors.green),
            SizedBox(width: 8),
            Expanded(child: Text('Every required step is complete.')),
          ]),
        ),
      );
    }
    return Card(
      color: Theme.of(context).colorScheme.surfaceContainerHighest,
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            for (final error in errors)
              Padding(
                padding: const EdgeInsets.only(bottom: 4),
                child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  const Icon(Icons.error_outline,
                      size: 16, color: Colors.redAccent),
                  const SizedBox(width: 6),
                  Expanded(child: Text(error)),
                ]),
              ),
            for (final warning in warnings)
              Padding(
                padding: const EdgeInsets.only(bottom: 4),
                child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  const Icon(Icons.info_outline, size: 16),
                  const SizedBox(width: 6),
                  Expanded(child: Text(warning)),
                ]),
              ),
          ],
        ),
      ),
    );
  }

  // ------------------------------------------------------------------ setup
  Widget _setupCard(BuildContext context, AppState state, RankingDetail ranking) {
    final research = state.researchDocs[ranking.projectId];
    return InfoCard(
      title: 'Ranking setup',
      icon: Icons.tune,
      actions: [
        TextButton.icon(
          onPressed: () => _editRankingDialog(context, state, ranking),
          icon: const Icon(Icons.edit, size: 16),
          label: const Text('Edit'),
        ),
        TextButton.icon(
          onPressed: () => _editCriteriaDialog(context, state, ranking),
          icon: const Icon(Icons.rule, size: 16),
          label: const Text('Criteria'),
        ),
      ],
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(ranking.title,
              style: Theme.of(context).textTheme.titleMedium),
          const SizedBox(height: 4),
          Text(
            '${ranking.format.toUpperCase()} · ${ranking.entryCount} entries · '
            '${ranking.orientation == 'landscape' ? '16:9' : '9:16'} · '
            '${ranking.tierLabels.isEmpty ? '' : 'tiers ${ranking.tierLabels.join(' / ')}'}',
            style: Theme.of(context).textTheme.bodySmall,
          ),
          const SizedBox(height: 8),
          DropdownButtonFormField<String>(
            key: const Key('rankingTopicPicker'),
            initialValue: (research?.topics.any((t) => t.id == ranking.topicId) ??
                    false)
                ? ranking.topicId
                : null,
            decoration: const InputDecoration(
              labelText: 'Researched topic',
              border: OutlineInputBorder(),
              isDense: true,
            ),
            items: [
              for (final topic in research?.topics ?? const <ResearchTopic>[])
                DropdownMenuItem(value: topic.id, child: Text(topic.title)),
            ],
            onChanged: (value) {
              if (value == null) return;
              state.updateRanking(
                  ranking.projectId, ranking.id, {'topic_id': value});
            },
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 8,
            runSpacing: 4,
            children: [
              for (final criterion in ranking.criteria)
                Chip(
                  label: Text('${criterion.name} ×${criterion.weight}'),
                  visualDensity: VisualDensity.compact,
                ),
            ],
          ),
          if (ranking.criteria.isEmpty)
            const Text('No criteria yet — a ranking needs at least one.'),
        ],
      ),
    );
  }

  // -------------------------------------------------------------- candidates
  Widget _candidatesCard(
      BuildContext context, AppState state, RankingDetail ranking) {
    return InfoCard(
      title: 'Candidates',
      icon: Icons.people_outline,
      actions: [
        TextButton.icon(
          key: const Key('rankingDiscover'),
          onPressed: _busy
              ? null
              : () async {
                  setState(() => _busy = true);
                  final result = await state.discoverRankingCandidates(
                      ranking.projectId, ranking.id);
                  if (!mounted) return;
                  setState(() => _busy = false);
                  if (result != null) {
                    final added = (result['added'] as List?)?.length ?? 0;
                    final skipped = (result['skipped'] as num?)?.toInt() ?? 0;
                    state.setNotice(added == 0
                        ? 'No new candidates in the saved research results.'
                        : 'Added $added candidate(s) from research; $skipped '
                            'already present.');
                  }
                },
          icon: const Icon(Icons.travel_explore, size: 16),
          label: const Text('Discover from research'),
        ),
        TextButton.icon(
          key: const Key('rankingAddCandidate'),
          onPressed: () => _addCandidateDialog(context, state, ranking),
          icon: const Icon(Icons.add, size: 16),
          label: const Text('Add manually'),
        ),
      ],
      child: ranking.candidates.isEmpty
          ? const Text(
              'No candidates yet. Discover them from a completed research '
              'search, or add them manually. Research candidates keep the '
              'provider result they came from.')
          : Column(
              children: [
                for (final candidate in ranking.candidates)
                  _candidateRow(context, state, ranking, candidate),
              ],
            ),
    );
  }

  Widget _candidateRow(BuildContext context, AppState state,
      RankingDetail ranking, RankingCandidate candidate) {
    final scheme = Theme.of(context).colorScheme;
    final inOrder = ranking.order.contains(candidate.id);
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      child: Padding(
        padding: const EdgeInsets.all(10),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(candidate.name,
                      style: Theme.of(context).textTheme.titleSmall),
                ),
                if (candidate.weightedScore != null)
                  Chip(
                    label: Text(
                        'score ${candidate.weightedScore!.toStringAsFixed(1)}'),
                    visualDensity: VisualDensity.compact,
                  ),
                const SizedBox(width: 6),
                Chip(
                  avatar: Icon(
                    candidate.isVerified
                        ? Icons.verified
                        : candidate.hasConflict
                            ? Icons.warning_amber
                            : Icons.help_outline,
                    size: 14,
                    color: candidate.isVerified
                        ? Colors.green
                        : candidate.hasConflict
                            ? Colors.orange
                            : scheme.outline,
                  ),
                  label: Text(candidate.verification.toLowerCase()),
                  visualDensity: VisualDensity.compact,
                ),
              ],
            ),
            if (candidate.description.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 4),
                child: Text(candidate.description,
                    maxLines: 2, overflow: TextOverflow.ellipsis),
              ),
            const SizedBox(height: 4),
            Wrap(
              spacing: 6,
              runSpacing: 4,
              children: [
                Chip(
                  label: Text(candidate.origin == 'research'
                      ? 'from research'
                      : 'manual'),
                  visualDensity: VisualDensity.compact,
                ),
                Chip(
                  label: Text('${candidate.evidenceIds.length} evidence'),
                  visualDensity: VisualDensity.compact,
                ),
                Chip(
                  label: Text('${candidate.sourceIds.length} source'),
                  visualDensity: VisualDensity.compact,
                ),
                for (final missing in candidate.missingInfo)
                  Chip(
                    label: Text(missing),
                    visualDensity: VisualDensity.compact,
                    backgroundColor: Colors.orange.withValues(alpha: 0.12),
                  ),
              ],
            ),
            if (candidate.conflicts.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 4),
                child: Text('Conflict: ${candidate.conflicts.join('; ')}',
                    style: TextStyle(color: Colors.orange.shade800)),
              ),
            const SizedBox(height: 4),
            Wrap(
              spacing: 4,
              children: [
                TextButton(
                  key: Key('rankingScoreButton_${candidate.id}'),
                  onPressed: () =>
                      _scoreDialog(context, state, ranking, candidate),
                  child: const Text('Score'),
                ),
                TextButton(
                  key: Key('rankingEvidenceButton_${candidate.id}'),
                  onPressed: () =>
                      _evidenceDialog(context, state, ranking, candidate),
                  child: const Text('Evidence'),
                ),
                TextButton(
                  onPressed: () =>
                      _editCandidateDialog(context, state, ranking, candidate),
                  child: const Text('Edit'),
                ),
                TextButton(
                  key: inOrder
                      ? Key('rankingUnrank_${candidate.id}')
                      : Key('rankingRank_${candidate.id}'),
                  onPressed: () {
                    final order = List<String>.from(ranking.order);
                    if (inOrder) {
                      order.remove(candidate.id);
                    } else {
                      if (order.length >= ranking.entryCount) {
                        state.setError(
                            'The ranking already has ${ranking.entryCount} entries.');
                        return;
                      }
                      order.add(candidate.id);
                    }
                    state.setRankingOrder(
                        ranking.projectId, ranking.id, order);
                  },
                  child: Text(inOrder ? 'Remove from order' : 'Add to order'),
                ),
                IconButton(
                  tooltip: 'Delete candidate',
                  onPressed: () async {
                    final confirmed = await _confirm(context, 'Delete candidate?',
                        '${candidate.name} is removed from this ranking.');
                    if (confirmed) {
                      await state.deleteRankingCandidate(
                          ranking.projectId, ranking.id, candidate.id);
                    }
                  },
                  icon: const Icon(Icons.delete_outline, size: 18),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  // ------------------------------------------------------------------ order
  Widget _orderCard(BuildContext context, AppState state, RankingDetail ranking) {
    final byId = {for (final c in ranking.candidates) c.id: c};
    return InfoCard(
      title: 'Ranking order',
      icon: Icons.format_list_numbered,
      actions: [
        TextButton.icon(
          key: const Key('rankingSuggest'),
          onPressed: () async {
            final result = await state.suggestRankingOrder(
                ranking.projectId, ranking.id);
            if (!context.mounted || result == null) return;
            final note = result['note']?.toString() ?? '';
            final applied = result['applied'] == true;
            if (!applied) {
              final confirmed = await _confirm(context, 'Apply suggested order?',
                  note);
              if (!confirmed) return;
              await state.suggestRankingOrder(ranking.projectId, ranking.id,
                  apply: true);
            } else {
              state.setNotice(note);
            }
          },
          icon: const Icon(Icons.auto_awesome, size: 16),
          label: const Text('Suggest from scores'),
        ),
      ],
      child: ranking.order.isEmpty
          ? const Text(
              'No order yet. Add candidates to the order, or let the engine '
              'suggest one from the scores you entered.')
          : Column(
              children: [
                for (final (index, id) in ranking.order.indexed)
                  Builder(builder: (context) {
                    final candidate = byId[id];
                    if (candidate == null) {
                      return const ListTile(
                          dense: true,
                          title: Text('Missing candidate in the order'));
                    }
                    return ListTile(
                      dense: true,
                      contentPadding: EdgeInsets.zero,
                      leading: CircleAvatar(
                        radius: 14,
                        child: Text('${index + 1}',
                            style: const TextStyle(fontSize: 11)),
                      ),
                      title: Text('${candidate.name}'
                          '${ranking.tierLabels.isEmpty ? '' : ''}'),
                      subtitle: Text([
                        if (candidate.weightedScore != null)
                          'weighted ${candidate.weightedScore!.toStringAsFixed(1)}',
                        if (ranking.tierLabels.isNotEmpty)
                          'tier ${ranking.tierLabels[((index * ranking.tierLabels.length) / ranking.order.length).floor().clamp(0, ranking.tierLabels.length - 1)]}',
                        if ((ranking.explanations[id] ?? '').isNotEmpty)
                          ranking.explanations[id]!,
                      ].where((s) => s.isNotEmpty).join(' · ')),
                      trailing: Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          IconButton(
                            tooltip: 'Edit explanation',
                            onPressed: () => _explanationDialog(
                                context, state, ranking, candidate),
                            icon: const Icon(Icons.notes, size: 16),
                          ),
                          IconButton(
                            tooltip: 'Move up',
                            onPressed: index == 0
                                ? null
                                : () {
                                    final order =
                                        List<String>.from(ranking.order);
                                    final item = order.removeAt(index);
                                    order.insert(index - 1, item);
                                    state.setRankingOrder(
                                        ranking.projectId, ranking.id, order);
                                  },
                            icon: const Icon(Icons.arrow_upward, size: 16),
                          ),
                          IconButton(
                            tooltip: 'Move down',
                            onPressed: index == ranking.order.length - 1
                                ? null
                                : () {
                                    final order =
                                        List<String>.from(ranking.order);
                                    final item = order.removeAt(index);
                                    order.insert(index + 1, item);
                                    state.setRankingOrder(
                                        ranking.projectId, ranking.id, order);
                                  },
                            icon: const Icon(Icons.arrow_downward, size: 16),
                          ),
                        ],
                      ),
                    );
                  }),
                const Divider(),
                Text(
                  'The order is yours. The engine can suggest one from your '
                  'scores, but it never silently replaces a manual choice.',
                  style: Theme.of(context).textTheme.bodySmall,
                ),
              ],
            ),
    );
  }

  // ----------------------------------------------------------------- script
  Widget _scriptCard(BuildContext context, AppState state, RankingDetail ranking) {
    return InfoCard(
      title: 'Narrative',
      icon: Icons.article_outlined,
      actions: [
        TextButton.icon(
          key: const Key('rankingScript'),
          onPressed: _busy
              ? null
              : () => _run(
                  () => state.generateRankingScript(
                      ranking.projectId, ranking.id),
                  'Narrative generated from the saved evidence.'),
          icon: const Icon(Icons.auto_awesome, size: 16),
          label: Text(ranking.scriptGenerated ? 'Regenerate' : 'Generate narrative'),
        ),
      ],
      child: ranking.sections.isEmpty
          ? const Text(
              'No narrative yet. The script is a deterministic projection of '
              'your order and the saved evidence — it never invents a fact.')
          : Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  '${ranking.sections.length} sections · estimated '
                  '${ranking.scriptTotalS.toStringAsFixed(1)}s · every factual '
                  'line links to a saved evidence record.',
                  style: Theme.of(context).textTheme.bodySmall,
                ),
                const SizedBox(height: 8),
                for (final section in ranking.sections)
                  _sectionTile(context, state, ranking, section),
              ],
            ),
    );
  }

  Widget _sectionTile(BuildContext context, AppState state,
      RankingDetail ranking, RankingSection section) {
    final color = switch (section.label) {
      'evidence_supported' => Colors.green,
      'unverified' => Colors.orange,
      _ => Colors.blueGrey,
    };
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      child: ExpansionTile(
        key: Key('rankingSection_${section.id}'),
        tilePadding: const EdgeInsets.symmetric(horizontal: 12),
        childrenPadding: const EdgeInsets.fromLTRB(12, 0, 12, 12),
        title: Text(section.title,
            style: Theme.of(context).textTheme.titleSmall),
        subtitle: Text(
          '${section.kind} · ${section.durationS.toStringAsFixed(1)}s'
          '${section.edited ? ' · edited' : ''}',
          style: Theme.of(context).textTheme.bodySmall,
        ),
        trailing: Chip(
          label: Text(section.labelTitle),
          visualDensity: VisualDensity.compact,
          side: BorderSide(color: color.withValues(alpha: 0.5)),
        ),
        children: [
          Align(
            alignment: Alignment.centerLeft,
            child: Text(section.narration),
          ),
          const SizedBox(height: 8),
          Align(
            alignment: Alignment.centerLeft,
            child: Text('Visual direction: ${section.visualDirection}',
                style: Theme.of(context).textTheme.bodySmall),
          ),
          if (section.facts.isNotEmpty) ...[
            const SizedBox(height: 8),
            for (final fact in section.facts)
              Padding(
                padding: const EdgeInsets.only(bottom: 4),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Icon(
                      fact.supported ? Icons.verified : Icons.help_outline,
                      size: 14,
                      color: fact.supported ? Colors.green : Colors.orange,
                    ),
                    const SizedBox(width: 6),
                    Expanded(
                      child: Text(
                        '${fact.text}${fact.quoteVerified ? ' · quote verified' : ' · quote not verified'}',
                        style: Theme.of(context).textTheme.bodySmall,
                      ),
                    ),
                  ],
                ),
              ),
          ],
          if (section.sourceIds.isNotEmpty)
            Align(
              alignment: Alignment.centerLeft,
              child: Text('Sources: ${section.sourceIds.join(', ')}',
                  style: Theme.of(context).textTheme.bodySmall),
            ),
          Align(
            alignment: Alignment.centerRight,
            child: TextButton(
              key: Key('rankingEditNarration_${section.id}'),
              onPressed: () => _editSectionDialog(
                  context, state, ranking, section),
              child: const Text('Edit narration'),
            ),
          ),
        ],
      ),
    );
  }

  // ------------------------------------------------------------------- plan
  Widget _planCard(BuildContext context, AppState state, RankingDetail ranking) {
    return InfoCard(
      title: 'Production plan',
      icon: Icons.view_timeline_outlined,
      actions: [
        TextButton.icon(
          key: const Key('rankingPlan'),
          onPressed: _busy
              ? null
              : () => _run(
                  () => state.generateRankingPlan(ranking.projectId, ranking.id),
                  'Production plan generated.'),
          icon: const Icon(Icons.auto_awesome, size: 16),
          label: Text(ranking.planGenerated ? 'Regenerate plan' : 'Generate plan'),
        ),
      ],
      child: ranking.planSegments.isEmpty
          ? const Text(
              'No production plan yet. It turns each narrative section into a '
              'segment with narration, a real project asset, timing, captions '
              'and attribution.')
          : Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  '${ranking.planSegments.length} segments · '
                  '${ranking.planTotalS.toStringAsFixed(1)}s · captions: '
                  '${ranking.planCaptions['mode'] ?? 'none'} '
                  '${ranking.planCaptions['burned'] == true ? '(burned)' : '(sidecar)'}',
                  style: Theme.of(context).textTheme.bodySmall,
                ),
                if ((ranking.planNarration['status'] ?? '') == 'failed')
                  Padding(
                    padding: const EdgeInsets.only(top: 4),
                    child: Text(
                      'Narration synthesis failed on the last render: '
                      '${ranking.planNarration['failures'] ?? ''}',
                      style: TextStyle(color: Colors.orange.shade800),
                    ),
                  ),
                const SizedBox(height: 8),
                for (final segment in ranking.planSegments)
                  ListTile(
                    dense: true,
                    contentPadding: EdgeInsets.zero,
                    leading: segment.requiresUserInput
                        ? const Tooltip(
                            message: 'Needs a visual from you',
                            child: Icon(Icons.image_not_supported_outlined,
                                size: 18, color: Colors.orange))
                        : const Icon(Icons.movie_outlined, size: 18),
                    title: Text(
                        '${segment.id} · ${segment.title.isEmpty ? segment.kind : segment.title}'),
                    subtitle: Text(
                      '${segment.durationS.toStringAsFixed(1)}s · '
                      '${segment.transition} · '
                      '${segment.requiresUserInput ? 'visual required' : 'asset ${segment.visualAssetId}'}'
                      '${segment.attribution.isEmpty ? '' : ' · ${segment.attribution}'}',
                    ),
                    trailing: TextButton(
                      onPressed: () => _editPlanDialog(
                          context, state, ranking, segment),
                      child: const Text('Edit'),
                    ),
                  ),
                if (ranking.planSegments
                    .any((segment) => segment.requiresUserInput))
                  Text(
                    'Segments marked “visual required” have no usable project '
                    'asset. The engine does not substitute stock footage.',
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
              ],
            ),
    );
  }

  // ----------------------------------------------------------------- render
  Widget _renderCard(BuildContext context, AppState state, RankingDetail ranking) {
    final job = state.activeJobForProject(
        ranking.projectId, 'ranking_render');
    final render = ranking.render;
    return InfoCard(
      title: 'Render',
      icon: Icons.movie_filter_outlined,
      actions: [
        FilledButton.icon(
          key: const Key('rankingRender'),
          onPressed: (job != null || _busy)
              ? null
              : () => _run(
                  () => state.startRankingRender(
                      ranking.projectId, ranking.id),
                  'Ranking render started.'),
          icon: const Icon(Icons.play_arrow, size: 16),
          label: Text(job != null ? 'Rendering…' : 'Render ranking'),
        ),
      ],
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'Rendering replays the production plan through the existing '
            'editor/render pipeline (same FFmpeg encode, same QC). Review the '
            'plan above before rendering.',
            style: Theme.of(context).textTheme.bodySmall,
          ),
          if (job != null) ...[
            const SizedBox(height: 8),
            LinearProgressIndicator(value: job.progressPct / 100.0),
            const SizedBox(height: 4),
            Text('${job.progressPct.toStringAsFixed(0)}% · ${job.message}'),
          ],
          if (render.isNotEmpty) ...[
            const SizedBox(height: 8),
            Text(
              '${render['width']}x${render['height']} · '
              '${(render['duration_s'] as num?)?.toStringAsFixed(1) ?? '?'}s · '
              '${((render['size_bytes'] as num?) ?? 0) ~/ 1024} KB',
              style: Theme.of(context).textTheme.titleSmall,
            ),
            SelectableText(render['path']?.toString() ?? '',
                style: const TextStyle(fontSize: 11)),
            Text(
              'Narration: ${render['narration_status'] ?? 'unknown'} · '
              'QC ${render['qc_passed'] == true ? 'passed' : 'failed'}',
              style: Theme.of(context).textTheme.bodySmall,
            ),
          ] else if (ranking.stage == 'render_failed')
            Text('Render failed: ${ranking.render['error'] ?? 'see engine log'}',
                style: TextStyle(color: Colors.red.shade700)),
        ],
      ),
    );
  }

  // ----------------------------------------------------------------- review
  Widget _reviewCard(BuildContext context, AppState state, RankingDetail ranking) {
    final approved = ranking.reviewStatus == 'approved';
    return InfoCard(
      title: 'Review & publication',
      icon: Icons.fact_check_outlined,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'Status: ${ranking.reviewStatus}'
            '${ranking.reviewNote.isEmpty ? '' : ' · ${ranking.reviewNote}'}',
          ),
          const SizedBox(height: 4),
          Text(
            'Approval is required before publication. Publishing uses the '
            'existing YouTube ledger; a ranking is published as the render it '
            'produced.',
            style: Theme.of(context).textTheme.bodySmall,
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 8,
            children: [
              FilledButton.icon(
                key: const Key('rankingApprove'),
                onPressed: !ranking.rendered || _busy
                    ? null
                    : () => _decisionDialog(context, state, ranking, 'approved'),
                icon: const Icon(Icons.check, size: 16),
                label: Text(approved ? 'Approved' : 'Approve'),
              ),
              OutlinedButton.icon(
                key: const Key('rankingReject'),
                onPressed: !ranking.rendered || _busy
                    ? null
                    : () => _decisionDialog(context, state, ranking, 'rejected'),
                icon: const Icon(Icons.close, size: 16),
                label: const Text('Reject'),
              ),
              if (ranking.rendered)
                OutlinedButton.icon(
                  onPressed: () => context.read<AppState>().setNotice(
                      'The render is available in Video Review and Publishing.'),
                  icon: const Icon(Icons.open_in_new, size: 16),
                  label: const Text('Where to publish'),
                ),
            ],
          ),
        ],
      ),
    );
  }

  // ---------------------------------------------------------------- dialogs
  Future<bool> _confirm(
      BuildContext context, String title, String message) async {
    final result = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text(title),
        content: Text(message),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(dialogContext, false),
              child: const Text('Cancel')),
          FilledButton(
              onPressed: () => Navigator.pop(dialogContext, true),
              child: const Text('Continue')),
        ],
      ),
    );
    return result == true;
  }

  Future<void> _createRankingDialog(
      BuildContext context, AppState state, String projectId) async {
    final title = TextEditingController();
    final entries = TextEditingController(text: '5');
    String? topicId;
    String format = 'top5';
    int entryCount = 5;
    String orientation = 'vertical';
    final research = state.researchDocs[projectId] ??
        (await state.loadResearch(projectId));
    if (!context.mounted) return;
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => StatefulBuilder(
        builder: (dialogContext, setDialogState) => AlertDialog(
          title: const Text('New ranking'),
          content: SizedBox(
            width: 460,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                TextField(
                  key: const Key('rankingTitleField'),
                  controller: title,
                  decoration: const InputDecoration(
                      labelText: 'Ranking title',
                      hintText: 'e.g. Best battery chemistries, ranked'),
                ),
                const SizedBox(height: 12),
                DropdownButtonFormField<String>(
                  key: const Key('rankingTopicPicker'),
                  initialValue: topicId,
                  decoration: const InputDecoration(labelText: 'Topic'),
                  items: [
                    for (final topic
                        in research?.topics ?? const <ResearchTopic>[])
                      DropdownMenuItem(
                          key: Key('rankingTopicOption_${topic.id}'),
                          value: topic.id, child: Text(topic.title)),
                  ],
                  onChanged: (value) => setDialogState(() => topicId = value),
                ),
                const SizedBox(height: 12),
                Row(children: [
                  Expanded(
                    child: DropdownButtonFormField<String>(
                      key: const Key('rankingFormatPicker'),
                      initialValue: format,
                      decoration: const InputDecoration(labelText: 'Format'),
                      items: const [
                        DropdownMenuItem(value: 'top5', child: Text('Top 5')),
                        DropdownMenuItem(value: 'top10', child: Text('Top 10')),
                        DropdownMenuItem(value: 'top20', child: Text('Top 20')),
                        DropdownMenuItem(
                            key: Key('rankingFormatOption_custom'),
                            value: 'custom',
                            child: Text('Custom')),
                        DropdownMenuItem(value: 'tier', child: Text('Tier list')),
                      ],
                      onChanged: (value) {
                        if (value == null) return;
                        setDialogState(() {
                          format = value;
                          if (value == 'top5') entryCount = 5;
                          if (value == 'top10') entryCount = 10;
                          if (value == 'top20') entryCount = 20;
                          entries.text = '$entryCount';
                        });
                      },
                    ),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: DropdownButtonFormField<String>(
                      initialValue: orientation,
                      decoration:
                          const InputDecoration(labelText: 'Delivery'),
                      items: const [
                        DropdownMenuItem(
                            value: 'vertical', child: Text('9:16 vertical')),
                        DropdownMenuItem(
                            value: 'landscape', child: Text('16:9 landscape')),
                      ],
                      onChanged: (value) {
                        if (value != null) {
                          setDialogState(() => orientation = value);
                        }
                      },
                    ),
                  ),
                ]),
                if (format == 'custom' || format == 'tier') ...[
                  const SizedBox(height: 12),
                  TextFormField(
                    key: const Key('rankingEntryCount'),
                    controller: entries,
                    decoration: const InputDecoration(
                        labelText: 'Number of entries (1-25)'),
                    keyboardType: TextInputType.number,
                    onChanged: (value) =>
                        entryCount = int.tryParse(value) ?? entryCount,
                  ),
                ],
              ],
            ),
          ),
          actions: [
            TextButton(
                onPressed: () => Navigator.pop(dialogContext),
                child: const Text('Cancel')),
            FilledButton(
              key: const Key('rankingCreateSubmit'),
              onPressed: () async {
                final name = title.text.trim();
                if (name.isEmpty) return;
                Navigator.pop(dialogContext);
                final created = await state.createRanking(
                  projectId,
                  title: name,
                  topicId: topicId,
                  format: format,
                  entryCount:
                      int.tryParse(entries.text.trim()) ?? entryCount,
                  orientation: orientation,
                );
                if (created != null && mounted) {
                  setState(() => _rankingId = created.id);
                }
              },
              child: const Text('Create'),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _editRankingDialog(
      BuildContext context, AppState state, RankingDetail ranking) async {
    final title = TextEditingController(text: ranking.title);
    int entryCount = ranking.entryCount;
    String orientation = ranking.orientation;
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => StatefulBuilder(
        builder: (dialogContext, setDialogState) => AlertDialog(
          title: const Text('Edit ranking'),
          content: Column(mainAxisSize: MainAxisSize.min, children: [
            TextField(
              controller: title,
              decoration: const InputDecoration(labelText: 'Title'),
            ),
            const SizedBox(height: 12),
            TextFormField(
              initialValue: '$entryCount',
              decoration: const InputDecoration(
                  labelText: 'Number of entries (1-25)'),
              keyboardType: TextInputType.number,
              onChanged: (value) =>
                  entryCount = int.tryParse(value) ?? entryCount,
            ),
            const SizedBox(height: 12),
            DropdownButtonFormField<String>(
              initialValue: orientation,
              decoration: const InputDecoration(labelText: 'Delivery'),
              items: const [
                DropdownMenuItem(
                    value: 'vertical', child: Text('9:16 vertical')),
                DropdownMenuItem(
                    value: 'landscape',
                    child: Text('16:9 landscape (derived delivery)')),
              ],
              onChanged: (value) {
                if (value != null) setDialogState(() => orientation = value);
              },
            ),
          ]),
          actions: [
            TextButton(
                onPressed: () => Navigator.pop(dialogContext),
                child: const Text('Cancel')),
            FilledButton(
              onPressed: () {
                Navigator.pop(dialogContext);
                state.updateRanking(ranking.projectId, ranking.id, {
                  'title': title.text.trim(),
                  'entry_count': entryCount,
                  'orientation': orientation,
                });
              },
              child: const Text('Save'),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _editCriteriaDialog(
      BuildContext context, AppState state, RankingDetail ranking) async {
    final rows = [
      for (final criterion in ranking.criteria)
        (TextEditingController(text: criterion.name),
            TextEditingController(text: '${criterion.weight}')),
    ];
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => StatefulBuilder(
        builder: (dialogContext, setDialogState) => AlertDialog(
          title: const Text('Ranking criteria'),
          content: SizedBox(
            width: 440,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                for (final (index, row) in rows.indexed)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 8),
                    child: Row(children: [
                      Expanded(
                          flex: 3,
                          child: TextField(
                              controller: row.$1,
                              decoration: const InputDecoration(
                                  labelText: 'Criterion'))),
                      const SizedBox(width: 8),
                      Expanded(
                          child: TextField(
                              controller: row.$2,
                              keyboardType: TextInputType.number,
                              decoration: const InputDecoration(
                                  labelText: 'Weight'))),
                      IconButton(
                        tooltip: 'Remove criterion',
                        onPressed: () =>
                            setDialogState(() => rows.removeAt(index)),
                        icon: const Icon(Icons.close, size: 16),
                      ),
                    ]),
                  ),
                TextButton.icon(
                  onPressed: () {
                    if (rows.length >= 8) return;
                    setDialogState(() => rows.add(
                        (TextEditingController(), TextEditingController(text: '1'))));
                  },
                  icon: const Icon(Icons.add, size: 16),
                  label: const Text('Add criterion'),
                ),
              ],
            ),
          ),
          actions: [
            TextButton(
                onPressed: () => Navigator.pop(dialogContext),
                child: const Text('Cancel')),
            FilledButton(
              onPressed: () {
                final criteria = [
                  for (final row in rows)
                    {
                      'name': row.$1.text.trim(),
                      'weight': double.tryParse(row.$2.text.trim()) ?? 0,
                    }
                ].where((c) => (c['name'] as String).isNotEmpty).toList();
                Navigator.pop(dialogContext);
                state.updateRanking(
                    ranking.projectId, ranking.id, {'criteria': criteria});
              },
              child: const Text('Save criteria'),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _addCandidateDialog(
      BuildContext context, AppState state, RankingDetail ranking) async {
    final name = TextEditingController();
    final description = TextEditingController();
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: const Text('Add candidate'),
        content: SizedBox(
          width: 460,
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            TextField(
              key: const Key('rankingCandidateName'),
              controller: name,
              decoration: const InputDecoration(
                  labelText: 'Name', hintText: 'Candidate name'),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: description,
              minLines: 2,
              maxLines: 4,
              decoration:
                  const InputDecoration(labelText: 'Description (optional)'),
            ),
          ]),
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(dialogContext),
              child: const Text('Cancel')),
          FilledButton(
            onPressed: () {
              final value = name.text.trim();
              if (value.isEmpty) return;
              Navigator.pop(dialogContext);
              _run(
                () => state.addRankingCandidate(
                    ranking.projectId, ranking.id, {
                  'name': value,
                  'description': description.text.trim(),
                }),
                'Candidate added.',
              );
            },
            child: const Text('Add'),
          ),
        ],
      ),
    );
  }

  Future<void> _editCandidateDialog(BuildContext context, AppState state,
      RankingDetail ranking, RankingCandidate candidate) async {
    final name = TextEditingController(text: candidate.name);
    final description =
        TextEditingController(text: candidate.description);
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: const Text('Edit candidate'),
        content: SizedBox(
          width: 460,
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            TextField(
                controller: name,
                decoration: const InputDecoration(labelText: 'Name')),
            const SizedBox(height: 12),
            TextField(
                controller: description,
                minLines: 2,
                maxLines: 4,
                decoration:
                    const InputDecoration(labelText: 'Description')),
          ]),
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(dialogContext),
              child: const Text('Cancel')),
          FilledButton(
            onPressed: () {
              Navigator.pop(dialogContext);
              state.updateRankingCandidate(
                  ranking.projectId, ranking.id, candidate.id, {
                'name': name.text.trim(),
                'description': description.text.trim(),
              });
            },
            child: const Text('Save'),
          ),
        ],
      ),
    );
  }

  Future<void> _scoreDialog(BuildContext context, AppState state,
      RankingDetail ranking, RankingCandidate candidate) async {
    final controllers = {
      for (final criterion in ranking.criteria)
        criterion.id: TextEditingController(
            text: candidate.scores[criterion.id]?.toString() ?? ''),
    };
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text('Score ${candidate.name}'),
        content: SizedBox(
          width: 380,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const Text(
                  '0-10 per criterion. The weighted score is computed from '
                  'the weights you set; it is not a scientific measurement.'),
              const SizedBox(height: 12),
              for (final criterion in ranking.criteria)
                Padding(
                  padding: const EdgeInsets.only(bottom: 8),
                  child: TextField(
                    key: Key('rankingScore_${criterion.id}'),
                    controller: controllers[criterion.id],
                    keyboardType: TextInputType.number,
                    decoration: InputDecoration(
                        labelText:
                            '${criterion.name} (weight ${criterion.weight})'),
                  ),
                ),
            ],
          ),
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(dialogContext),
              child: const Text('Cancel')),
          FilledButton(
            key: const Key('rankingSaveScores'),
            onPressed: () {
              final scores = <String, dynamic>{};
              controllers.forEach((id, controller) {
                final value = controller.text.trim();
                if (value.isEmpty) {
                  scores[id] = null;
                } else {
                  scores[id] = double.tryParse(value);
                }
              });
              Navigator.pop(dialogContext);
              state.updateRankingCandidate(
                  ranking.projectId, ranking.id, candidate.id,
                  {'scores': scores});
            },
            child: const Text('Save scores'),
          ),
        ],
      ),
    );
  }

  Future<void> _evidenceDialog(BuildContext context, AppState state,
      RankingDetail ranking, RankingCandidate candidate) async {
    final research = state.researchDocs[ranking.projectId];
    final evidence = research?.evidence ?? const <Map<String, dynamic>>[];
    final selected = Set<String>.from(candidate.evidenceIds);
    if (evidence.isEmpty) {
      state.setError(
          'This project has no saved evidence. Add sources and evidence in '
          'Content Research first.');
      return;
    }
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => StatefulBuilder(
        builder: (dialogContext, setDialogState) => AlertDialog(
          title: Text('Evidence for ${candidate.name}'),
          content: SizedBox(
            width: 560,
            height: 380,
            child: ListView(
              children: [
                for (final record in evidence)
                  CheckboxListTile(
                    key: Key('rankingEvidence_${record['id']}'),
                    dense: true,
                    value: selected.contains(record['id']?.toString()),
                    title: Text(record['claim']?.toString() ?? '',
                        maxLines: 2, overflow: TextOverflow.ellipsis),
                    subtitle: Text([
                      record['verification']?.toString() ?? 'UNVERIFIED',
                      if (record['quote_verified'] == true) 'quote verified',
                    ].join(' · ')),
                    onChanged: (value) {
                      final id = record['id']?.toString() ?? '';
                      setDialogState(() {
                        if (value == true) {
                          selected.add(id);
                        } else {
                          selected.remove(id);
                        }
                      });
                    },
                  ),
              ],
            ),
          ),
          actions: [
            TextButton(
                onPressed: () => Navigator.pop(dialogContext),
                child: const Text('Cancel')),
            FilledButton(
              key: const Key('rankingAttachEvidence'),
              onPressed: () {
                final sourceIds = <String>{};
                for (final record in evidence) {
                  if (!selected.contains(record['id']?.toString())) continue;
                  for (final source in (record['source_ids'] as List?) ?? const []) {
                    sourceIds.add(source.toString());
                  }
                }
                Navigator.pop(dialogContext);
                state.updateRankingCandidate(
                    ranking.projectId, ranking.id, candidate.id, {
                  'evidence_ids': selected.toList(),
                  'source_ids': sourceIds.toList(),
                });
              },
              child: const Text('Attach evidence'),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _explanationDialog(BuildContext context, AppState state,
      RankingDetail ranking, RankingCandidate candidate) async {
    final controller =
        TextEditingController(text: ranking.explanations[candidate.id] ?? '');
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text('Why is ${candidate.name} here?'),
        content: TextField(
          controller: controller,
          minLines: 3,
          maxLines: 6,
          decoration: const InputDecoration(
              labelText: 'Explanation for this position (optional)'),
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(dialogContext),
              child: const Text('Cancel')),
          FilledButton(
            onPressed: () {
              Navigator.pop(dialogContext);
              final current = Map<String, String>.from(ranking.explanations);
              current[candidate.id] = controller.text.trim();
              state.updateRanking(
                  ranking.projectId, ranking.id, {'explanations': current});
            },
            child: const Text('Save'),
          ),
        ],
      ),
    );
  }

  Future<void> _editSectionDialog(BuildContext context, AppState state,
      RankingDetail ranking, RankingSection section) async {
    final narration = TextEditingController(text: section.narration);
    final visual = TextEditingController(text: section.visualDirection);
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text(section.title),
        content: SizedBox(
          width: 560,
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            TextField(
              key: const Key('rankingNarrationField'),
              controller: narration,
              minLines: 5,
              maxLines: 10,
              decoration: const InputDecoration(labelText: 'Narration'),
            ),
            const SizedBox(height: 12),
            TextField(
                controller: visual,
                minLines: 1,
                maxLines: 3,
                decoration:
                    const InputDecoration(labelText: 'Visual direction')),
            const SizedBox(height: 8),
            const Text(
              'Citations and the evidence label stay with the section; an '
              'edit cannot add or upgrade a source.',
              style: TextStyle(fontSize: 11),
            ),
          ]),
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(dialogContext),
              child: const Text('Cancel')),
          FilledButton(
            key: const Key('rankingSaveSection'),
            onPressed: () {
              Navigator.pop(dialogContext);
              state.updateRankingSection(
                  ranking.projectId, ranking.id, section.id, {
                'narration': narration.text.trim(),
                'visual_direction': visual.text.trim(),
              });
            },
            child: const Text('Save section'),
          ),
        ],
      ),
    );
  }

  Future<void> _editPlanDialog(BuildContext context, AppState state,
      RankingDetail ranking, RankingPlanSegment segment) async {
    final duration =
        TextEditingController(text: segment.durationS.toStringAsFixed(1));
    final scene = TextEditingController(text: segment.sceneDescription);
    String transition = segment.transition;
    final assets = state.assets[ranking.projectId] ?? const <CreatorAsset>[];
    String? assetId = segment.visualAssetId;
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => StatefulBuilder(
        builder: (dialogContext, setDialogState) => AlertDialog(
          title: Text(segment.title.isEmpty ? segment.kind : segment.title),
          content: SizedBox(
            width: 520,
            child: Column(mainAxisSize: MainAxisSize.min, children: [
              Row(children: [
                Expanded(
                  child: TextField(
                    controller: duration,
                    keyboardType: TextInputType.number,
                    decoration:
                        const InputDecoration(labelText: 'Duration (1-60 s)'),
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: DropdownButtonFormField<String>(
                    initialValue: transition,
                    decoration: const InputDecoration(labelText: 'Transition'),
                    items: const [
                      DropdownMenuItem(value: 'cut', child: Text('Cut')),
                      DropdownMenuItem(value: 'fade', child: Text('Fade')),
                      DropdownMenuItem(value: 'slide', child: Text('Slide')),
                    ],
                    onChanged: (value) {
                      if (value != null) {
                        setDialogState(() => transition = value);
                      }
                    },
                  ),
                ),
              ]),
              const SizedBox(height: 12),
              DropdownButtonFormField<String?>(
                initialValue: assetId,
                isExpanded: true,
                decoration: const InputDecoration(labelText: 'Visual asset'),
                items: [
                  const DropdownMenuItem<String?>(
                      value: null, child: Text('No asset (requires input)')),
                  for (final asset in assets)
                    DropdownMenuItem<String?>(
                      value: asset.id,
                      child: Text(
                          '${asset.originalFilename} · ${asset.type}',
                          overflow: TextOverflow.ellipsis),
                    ),
                ],
                onChanged: (value) => setDialogState(() => assetId = value),
              ),
              const SizedBox(height: 12),
              TextField(
                  controller: scene,
                  minLines: 1,
                  maxLines: 3,
                  decoration:
                      const InputDecoration(labelText: 'Scene description')),
            ]),
          ),
          actions: [
            TextButton(
                onPressed: () => Navigator.pop(dialogContext),
                child: const Text('Cancel')),
            FilledButton(
              onPressed: () {
                Navigator.pop(dialogContext);
                state.updateRankingPlanSegment(
                    ranking.projectId, ranking.id, segment.id, {
                  'duration_s': double.tryParse(duration.text.trim()) ??
                      segment.durationS,
                  'transition': transition,
                  'scene_description': scene.text.trim(),
                  'visual_asset_id': assetId,
                });
              },
              child: const Text('Save segment'),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _decisionDialog(BuildContext context, AppState state,
      RankingDetail ranking, String decision) async {
    final reviewer = TextEditingController();
    final note = TextEditingController();
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text(decision == 'approved' ? 'Approve ranking' : 'Reject ranking'),
        content: SizedBox(
          width: 420,
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            TextField(
              key: const Key('rankingReviewerField'),
              controller: reviewer,
              maxLines: 1,
              decoration:
                  const InputDecoration(labelText: 'Reviewer (required)'),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: note,
              maxLines: 1,
              decoration: const InputDecoration(labelText: 'Note (optional)'),
            ),
          ]),
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(dialogContext),
              child: const Text('Cancel')),
          FilledButton(
            key: Key('rankingDecision_$decision'),
            onPressed: () async {
              final name = reviewer.text.trim();
              if (name.isEmpty) return;
              Navigator.pop(dialogContext);
              await _run(
                () => state.reviewRanking(ranking.projectId, ranking.id,
                    decision, name,
                    note: note.text.trim()),
                'Review decision recorded.',
              );
            },
            child: Text(decision == 'approved' ? 'Approve' : 'Reject'),
          ),
        ],
      ),
    );
  }
}

/// Small holder so the render-job watcher can be called without touching
/// private state (keeps the build method readable).
class RankingsView {
  const RankingsView(this.state, this.ranking);
  final AppState state;
  final RankingDetail ranking;
}
