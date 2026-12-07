import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../models/models.dart';
import '../../state/app_state.dart';
import '../widgets/common.dart';

/// Content Research (Milestone C): topic discovery, real provider results,
/// saved sources with provenance and rights, evidence with verification
/// states, generated reports and content ideas.
///
/// Every row here comes from `research.json` or a provider response the engine
/// actually received. Nothing is pre-filled: an empty project says so.
class ResearchPage extends StatefulWidget {
  const ResearchPage({super.key});

  @override
  State<ResearchPage> createState() => _ResearchPageState();
}

const _kCapabilities = [
  ('web_search', 'Web search'),
  ('news_search', 'News / articles'),
  ('video_search', 'Video discovery'),
];

class _ResearchPageState extends State<ResearchPage> {
  final _query = TextEditingController();
  String? _projectId;
  int _tab = 0;
  String _capability = 'web_search';
  String? _provider;
  String? _activeJobId;
  List<Map<String, dynamic>> _suggestions = const [];
  bool _busy = false;

  static const _tabs = [
    (0, 'Discover', Icons.travel_explore),
    (1, 'Sources', Icons.link),
    (2, 'Evidence', Icons.fact_check_outlined),
    (3, 'Reports', Icons.description_outlined),
    (4, 'Ideas', Icons.lightbulb_outline),
  ];

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final state = context.read<AppState>();
      state.refreshProjects();
      state.loadResearchProviders();
      final projects = state.projects.where((p) => !p.isCorrupt).toList();
      if (projects.isNotEmpty) {
        setState(() => _projectId = projects.first.id);
        state.loadResearch(projects.first.id);
      }
    });
  }

  @override
  void dispose() {
    _query.dispose();
    super.dispose();
  }

  ProjectResearch? get _doc => _projectId == null
      ? null
      : context.read<AppState>().researchDocs[_projectId];

  Future<void> _refresh() async {
    final state = context.read<AppState>();
    await state.loadResearchProviders();
    if (_projectId != null) await state.loadResearch(_projectId!);
  }

  Future<void> _waitForJob(String jobId) async {
    final state = context.read<AppState>();
    final deadline = DateTime.now().add(const Duration(minutes: 2));
    while (mounted && DateTime.now().isBefore(deadline)) {
      final job = state.jobs[jobId];
      if (job != null && job.isTerminal) return;
      await Future<void>.delayed(const Duration(milliseconds: 200));
    }
  }

  Future<void> _runSearch() async {
    final projectId = _projectId;
    final query = _query.text.trim();
    if (projectId == null || query.isEmpty) return;
    final state = context.read<AppState>();
    setState(() => _busy = true);
    final jobId = await state.startResearchSearch(
      projectId,
      query: query,
      capability: _capability,
      provider: _provider,
    );
    if (jobId != null) {
      setState(() => _activeJobId = jobId);
      await _waitForJob(jobId);
      await state.loadResearch(projectId);
      await state.loadResearchProviders();
    }
    if (mounted) {
      setState(() {
        _busy = false;
        _activeJobId = null;
      });
    }
  }

  Future<void> _retrieveSource(Map<String, dynamic> source) async {
    final projectId = _projectId;
    if (projectId == null) return;
    final state = context.read<AppState>();
    final jobId = await state.fetchResearchSource(
      projectId,
      source['url']?.toString() ?? '',
      sourceId: source['id']?.toString(),
    );
    if (jobId == null) return;
    setState(() => _busy = true);
    await _waitForJob(jobId);
    await state.loadResearch(projectId);
    if (mounted) setState(() => _busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final projects = state.projects.where((p) => !p.isCorrupt).toList();
    if (_projectId == null && projects.isNotEmpty) {
      // Adopt the first project after an async load without a setState in build.
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted && _projectId == null) {
          setState(() => _projectId = projects.first.id);
          state.loadResearch(projects.first.id);
        }
      });
    }
    final doc = _projectId == null ? null : state.researchDocs[_projectId];

    return Scaffold(
      appBar: AppBar(
        title: const Text('Content Research'),
        actions: [
          IconButton(
            tooltip: 'Refresh',
            key: const Key('researchRefresh'),
            onPressed: _refresh,
            icon: const Icon(Icons.refresh),
          ),
          const SizedBox(width: 8),
        ],
      ),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          _projectPicker(state, projects),
          const SizedBox(height: 12),
          _providerCard(state),
          const SizedBox(height: 12),
          if (projects.isEmpty)
            const SizedBox(
              height: 320,
              child: EmptyState(
                icon: Icons.folder_off_outlined,
                title: 'No project yet',
                message: 'Research records belong to a project. Create one '
                    'first, then search, save sources and record evidence here.',
              ),
            )
          else ...[
            _tabStrip(),
            const SizedBox(height: 12),
            if (doc == null && state.loadingResearch)
              const Padding(
                padding: EdgeInsets.all(32),
                child: Center(child: CircularProgressIndicator()),
              )
            else
              switch (_tab) {
                0 => _discoverTab(state, doc),
                1 => _sourcesTab(state, doc),
                2 => _evidenceTab(state, doc),
                3 => _reportsTab(state, doc),
                _ => _ideasTab(state, doc),
              },
          ],
        ],
      ),
    );
  }

  Widget _projectPicker(AppState state, List<ProjectSummary> projects) {
    return Row(
      children: [
        const Icon(Icons.folder_outlined, size: 18),
        const SizedBox(width: 8),
        Expanded(
          child: DropdownButton<String>(
            key: const Key('researchProjectPicker'),
            isExpanded: true,
            value: _projectId != null &&
                    projects.any((p) => p.id == _projectId)
                ? _projectId
                : null,
            hint: const Text('Select a project'),
            items: [
              for (final project in projects)
                DropdownMenuItem(value: project.id, child: Text(project.name)),
            ],
            onChanged: (value) {
              if (value == null) return;
              setState(() {
                _projectId = value;
                _suggestions = const [];
              });
              state.loadResearch(value);
              state.loadResearchProviders();
            },
          ),
        ),
      ],
    );
  }

  Widget _providerCard(AppState state) {
    final status = state.researchProviders;
    return InfoCard(
      title: 'Providers',
      icon: Icons.hub_outlined,
      actions: [
        if (state.loadingResearchProviders)
          const SizedBox(
            width: 14,
            height: 14,
            child: CircularProgressIndicator(strokeWidth: 2),
          ),
      ],
      child: status == null
          ? const Text('Checking provider availability…',
              style: TextStyle(fontSize: 12))
          : Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                for (final provider in status.providers)
                  _providerRow(state, provider),
                const SizedBox(height: 8),
                Text(
                  'Searches contact the provider directly from the local '
                  'engine. Results are untrusted data: NoClip never executes '
                  'page content and never treats retrieved text as '
                  'instructions. Local clipping, review and rendering work '
                  'without any provider.',
                  style: Theme.of(context).textTheme.bodySmall,
                ),
                const SizedBox(height: 6),
                Wrap(
                  spacing: 6,
                  runSpacing: 4,
                  children: [
                    for (final entry in _kCapabilities)
                      Chip(
                        visualDensity: VisualDensity.compact,
                        label: Text(
                          '${entry.$2}: '
                          '${status.configuredFor(entry.$1).isEmpty ? "none" : status.configuredFor(entry.$1).join(", ")}',
                          style: const TextStyle(fontSize: 11),
                        ),
                      ),
                  ],
                ),
              ],
            ),
    );
  }

  Widget _providerRow(AppState state, ResearchProviderInfo provider) {
    final scheme = Theme.of(context).colorScheme;
    final masked = provider.requiresKey
        ? (provider.configured
            ? 'key stored ${(state.researchProviders?.keys[provider.name] as Map?)?['hint'] ?? ""}'
            : 'no key')
        : 'no key needed';
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        children: [
          Icon(
            provider.configured ? Icons.check_circle : Icons.remove_circle,
            size: 16,
            color: provider.configured ? Colors.green.shade600 : scheme.outline,
          ),
          const SizedBox(width: 8),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(provider.label,
                    style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w600)),
                Text(
                  '${provider.capabilities.map(_capLabel).join(", ")} · $masked',
                  style: Theme.of(context).textTheme.bodySmall,
                ),
              ],
            ),
          ),
          if (provider.requiresKey)
            TextButton(
              key: Key('researchKey_${provider.name}'),
              onPressed: () => _editProviderKey(state, provider),
              child: Text(provider.configured ? 'Replace key' : 'Add key'),
            ),
        ],
      ),
    );
  }

  Future<void> _editProviderKey(
      AppState state, ResearchProviderInfo provider) async {
    final controller = TextEditingController();
    final action = await showDialog<String>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text('${provider.label} API key'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text(
              'Stored as a DPAPI-encrypted blob for this Windows user. It is '
              'never written to project files, logs or the UI.',
              style: TextStyle(fontSize: 12),
            ),
            const SizedBox(height: 12),
            TextField(
              key: const Key('researchKeyField'),
              controller: controller,
              obscureText: true,
              autofocus: true,
              decoration: const InputDecoration(labelText: 'API key'),
            ),
          ],
        ),
        actions: [
          if (provider.configured)
            TextButton(
              onPressed: () => Navigator.pop(dialogContext, 'clear'),
              child: const Text('Remove stored key'),
            ),
          TextButton(
            onPressed: () => Navigator.pop(dialogContext),
            child: const Text('Cancel'),
          ),
          FilledButton(
            key: const Key('researchKeySave'),
            onPressed: () => Navigator.pop(dialogContext, 'save'),
            child: const Text('Save'),
          ),
        ],
      ),
    );
    if (action == 'clear') {
      await state.clearResearchProviderKey(provider.name);
    } else if (action == 'save') {
      final value = controller.text.trim();
      if (value.isNotEmpty) {
        await state.saveResearchProviderKey(provider.name, value);
      }
    }
    // Dialog controllers are released with the dialog route;
    // disposing them here races the route's exit animation.
  }

  Widget _tabStrip() {
    return Wrap(
      spacing: 8,
      runSpacing: 4,
      children: [
        for (final tab in _tabs)
          ChoiceChip(
            key: Key('researchTab${tab.$2}'),
            selected: _tab == tab.$1,
            avatar: Icon(tab.$3, size: 16),
            label: Text(tab.$2),
            onSelected: (_) => setState(() => _tab = tab.$1),
          ),
      ],
    );
  }

  // ------------------------------------------------------------- discover
  Widget _discoverTab(AppState state, ProjectResearch? doc) {
    final searches = (doc?.searches ?? const [])
        .map(ResearchSearch.fromJson)
        .toList()
        .reversed
        .toList();
    final latest = searches.isEmpty ? null : searches.first;
    final activeJob = _activeJobId == null ? null : state.jobs[_activeJobId];
    final configured =
        state.researchProviders?.configuredFor(_capability) ?? const <String>[];

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        InfoCard(
          title: 'Topic discovery',
          icon: Icons.search,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Wrap(
                spacing: 8,
                runSpacing: 8,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  SizedBox(
                    width: 320,
                    child: TextField(
                      key: const Key('researchSearchField'),
                      controller: _query,
                      onSubmitted: (_) => _runSearch(),
                      decoration: const InputDecoration(
                        isDense: true,
                        labelText: 'Topic, subject or question',
                        hintText: 'e.g. battery recycling',
                      ),
                    ),
                  ),
                  DropdownButton<String>(
                    key: const Key('researchCapability'),
                    value: _capability,
                    items: [
                      for (final entry in _kCapabilities)
                        DropdownMenuItem(
                            value: entry.$1, child: Text(entry.$2)),
                    ],
                    onChanged: (value) {
                      if (value == null) return;
                      setState(() {
                        _capability = value;
                        _provider = null;
                      });
                    },
                  ),
                  DropdownButton<String?>(
                    key: const Key('researchProviderPicker'),
                    value: _provider,
                    hint: const Text('Auto provider'),
                    items: [
                      const DropdownMenuItem<String?>(
                          value: null, child: Text('Auto provider')),
                      for (final name in configured)
                        DropdownMenuItem<String?>(
                            value: name,
                            child: Text(
                                state.researchProviders?.byName(name)?.label ??
                                    name)),
                    ],
                    onChanged: (value) => setState(() => _provider = value),
                  ),
                  FilledButton.icon(
                    key: const Key('researchSearchButton'),
                    onPressed: _busy || configured.isEmpty ? null : _runSearch,
                    icon: const Icon(Icons.travel_explore, size: 18),
                    label: const Text('Search'),
                  ),
                ],
              ),
              if (configured.isEmpty) ...[
                const SizedBox(height: 8),
                Text(
                  'No configured provider supports '
                  '${_capLabels[_capability] ?? _capability}. Add an Exa key '
                  'above, or choose Web search (Wikipedia needs no key). '
                  'Nothing is simulated when a provider is unavailable.',
                  style: Theme.of(context)
                      .textTheme
                      .bodySmall
                      ?.copyWith(color: Theme.of(context).colorScheme.error),
                ),
              ],
              if (activeJob != null) ...[
                const SizedBox(height: 10),
                LinearProgressIndicator(
                  value: (activeJob.progressPct / 100).clamp(0.0, 1.0),
                ),
                const SizedBox(height: 4),
                Text(activeJob.message,
                    style: Theme.of(context).textTheme.bodySmall),
              ],
            ],
          ),
        ),
        const SizedBox(height: 12),
        if (latest == null)
          const SizedBox(
            height: 220,
            child: EmptyState(
              icon: Icons.travel_explore,
              title: 'No searches yet',
              message: 'Enter a topic above. The query, provider, retrieval '
                  'time and result fields are stored in this project. Missing '
                  'fields stay marked unavailable.',
            ),
          )
        else
          _searchResults(state, latest),
        if (searches.length > 1) ...[
          const SizedBox(height: 12),
          InfoCard(
            title: 'Search history',
            icon: Icons.history,
            child: Column(
              children: [
                for (final search in searches.skip(1).take(10))
                  ListTile(
                    dense: true,
                    contentPadding: EdgeInsets.zero,
                    title: Text('${search.query} · ${search.resultCount} result(s)'),
                    subtitle: Text(
                        '${search.provider} · ${search.status} · ${search.startedAt}'),
                  ),
              ],
            ),
          ),
        ],
      ],
    );
  }

  Widget _searchResults(AppState state, ResearchSearch search) {
    return InfoCard(
      title: '"${search.query}"',
      icon: Icons.manage_search,
      actions: [
        Chip(
          visualDensity: VisualDensity.compact,
          label: Text('${search.status} · ${search.resultCount}',
              style: const TextStyle(fontSize: 11)),
        ),
      ],
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'Provider: ${search.provider} · capability: '
            '${_capLabels[search.capability] ?? search.capability} · '
            'retrieved ${search.startedAt}',
            style: Theme.of(context).textTheme.bodySmall,
          ),
          if (search.errors.isNotEmpty) ...[
            const SizedBox(height: 6),
            for (final error in search.errors)
              Text(
                '${error['provider']}: [${error['kind']}] ${error['message']}',
                style: TextStyle(
                    fontSize: 12, color: Theme.of(context).colorScheme.error),
              ),
          ],
          const SizedBox(height: 8),
          if (search.results.isEmpty)
            const Text('No results were returned. Nothing was invented.',
                style: TextStyle(fontSize: 12))
          else
            for (final result in search.results) _resultRow(state, search, result),
        ],
      ),
    );
  }

  Widget _resultRow(AppState state, ResearchSearch search,
      Map<String, dynamic> result) {
    final published = result['published_at']?.toString();
    final retrieved = result['retrieved_at']?.toString();
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    result['title']?.toString() ?? '(untitled result)',
                    style: const TextStyle(fontWeight: FontWeight.w600),
                  ),
                ),
                TextButton.icon(
                  key: Key('researchSave_${result['url']}'),
                  onPressed: () => _saveResult(state, search, result),
                  icon: const Icon(Icons.bookmark_add_outlined, size: 16),
                  label: const Text('Save'),
                ),
                IconButton(
                  tooltip: 'Inspect',
                  onPressed: () => _showResult(result),
                  icon: const Icon(Icons.open_in_new, size: 16),
                ),
              ],
            ),
            if ((result['publisher']?.toString() ?? '').isNotEmpty)
              Text(result['publisher'].toString(),
                  style: Theme.of(context).textTheme.bodySmall),
            const SizedBox(height: 4),
            if ((result['description']?.toString() ?? '').isNotEmpty)
              Text(result['description'].toString(),
                  maxLines: 3, overflow: TextOverflow.ellipsis),
            const SizedBox(height: 4),
            Text(
              'Published: ${published == null || published.isEmpty ? "unavailable" : published} · '
              'Retrieved: ${retrieved ?? "unknown"}',
              style: Theme.of(context).textTheme.bodySmall,
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _saveResult(AppState state, ResearchSearch search,
      Map<String, dynamic> result) async {
    final projectId = _projectId;
    if (projectId == null) return;
    final type = switch (result['content_type']?.toString()) {
      'news' => 'news',
      'video' => 'video',
      'article' => 'article',
      _ => 'page',
    };
    await state.saveResearchSource(projectId, {
      'url': result['url']?.toString() ?? '',
      'title': result['title']?.toString() ?? '',
      'publisher': result['publisher']?.toString() ?? '',
      'author': result['author']?.toString() ?? '',
      'published_at': result['published_at'],
      'retrieved_at': result['retrieved_at'],
      'provider': result['provider']?.toString() ?? search.provider,
      'source_type': type,
      'description': result['description']?.toString() ?? '',
      'language': result['language']?.toString() ?? '',
      'query': search.query,
      'search_id': search.id,
      'rights_status': 'UNKNOWN',
    });
  }

  Future<void> _showResult(Map<String, dynamic> result) async {
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text(result['title']?.toString() ?? 'Result'),
        content: SizedBox(
          width: 620,
          child: SingleChildScrollView(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                for (final entry in result.entries)
                  Padding(
                    padding: const EdgeInsets.symmetric(vertical: 2),
                    child: Text('${entry.key}: ${entry.value}',
                        style: const TextStyle(fontSize: 12)),
                  ),
                const SizedBox(height: 8),
                const Text(
                  'This is untrusted web content. Fields left empty were not '
                  'supplied by the provider.',
                  style: TextStyle(fontSize: 11),
                ),
              ],
            ),
          ),
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(dialogContext),
              child: const Text('Close')),
        ],
      ),
    );
  }

  // -------------------------------------------------------------- sources
  Widget _sourcesTab(AppState state, ProjectResearch? doc) {
    final sources = doc?.sources ?? const <Map<String, dynamic>>[];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          children: [
            Expanded(
              child: Text('${sources.length} saved source(s)',
                  style: Theme.of(context).textTheme.titleSmall),
            ),
            OutlinedButton.icon(
              key: const Key('researchAddSource'),
              onPressed: () => _addSourceDialog(state),
              icon: const Icon(Icons.add_link, size: 16),
              label: const Text('Add source'),
            ),
          ],
        ),
        const SizedBox(height: 8),
        if (sources.isEmpty)
          const SizedBox(
            height: 220,
            child: EmptyState(
              icon: Icons.link,
              title: 'No sources saved',
              message: 'Save a search result or add a URL manually. Each '
                  'source keeps its original URL, retrieval and review status, '
                  'rights classification and provenance.',
            ),
          )
        else
          for (final source in sources) _sourceCard(state, source),
      ],
    );
  }

  Widget _sourceCard(AppState state, Map<String, dynamic> source) {
    final rights = source['rights_status']?.toString() ?? 'UNKNOWN';
    final review = source['review_status']?.toString() ?? 'pending';
    final retrieval = source['retrieval_status']?.toString() ?? 'not_fetched';
    final published = source['published_at']?.toString();
    final retrieved = source['retrieved_at']?.toString();
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(source['title']?.toString().isNotEmpty == true
                      ? source['title'].toString()
                      : source['url']?.toString() ?? '(source)'),
                ),
                _chip(review, review == 'approved'
                    ? Colors.green
                    : review == 'rejected'
                        ? Colors.red
                        : null),
                const SizedBox(width: 4),
                _chip(rights.replaceAll('_', ' '), null),
                PopupMenuButton<String>(
                  key: Key('researchSourceMenu_${source['id']}'),
                  onSelected: (action) async {
                    switch (action) {
                      case 'fetch':
                        await _retrieveSource(source);
                      case 'approve':
                        await state.updateResearchItem(
                            _projectId!, 'sources', source['id'].toString(),
                            {'review_status': 'approved'});
                      case 'reject':
                        await state.updateResearchItem(
                            _projectId!, 'sources', source['id'].toString(),
                            {'review_status': 'rejected'});
                      case 'rights':
                        await _editRights(state, source);
                      case 'inspect':
                        await _inspectSource(state, source);
                      case 'delete':
                        await state.deleteResearchItem(
                            _projectId!, 'sources', source['id'].toString());
                    }
                  },
                  itemBuilder: (_) => const [
                    PopupMenuItem(value: 'inspect', child: Text('Inspect')),
                    PopupMenuItem(
                        value: 'fetch', child: Text('Retrieve page')),
                    PopupMenuItem(value: 'approve', child: Text('Approve')),
                    PopupMenuItem(value: 'reject', child: Text('Reject')),
                    PopupMenuItem(
                        value: 'rights', child: Text('Usage rights…')),
                    PopupMenuItem(value: 'delete', child: Text('Delete')),
                  ],
                ),
              ],
            ),
            SelectableText(source['url']?.toString() ?? '',
                style: Theme.of(context).textTheme.bodySmall),
            const SizedBox(height: 4),
            Wrap(
              spacing: 8,
              runSpacing: 2,
              children: [
                Text('Retrieval: $retrieval',
                    style: Theme.of(context).textTheme.bodySmall),
                Text('Published: ${published ?? "unavailable"}',
                    style: Theme.of(context).textTheme.bodySmall),
                Text('Retrieved: ${retrieved ?? "never"}',
                    style: Theme.of(context).textTheme.bodySmall),
                if ((source['provider']?.toString() ?? '').isNotEmpty)
                  Text('Provider: ${source['provider']}',
                      style: Theme.of(context).textTheme.bodySmall),
              ],
            ),
            if ((source['retrieval_error']?.toString() ?? '').isNotEmpty)
              Text(source['retrieval_error'].toString(),
                  style: TextStyle(
                      fontSize: 11, color: Theme.of(context).colorScheme.error)),
            if ((source['rights_basis']?.toString() ?? '').isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 4),
                child: Text('Rights basis: ${source['rights_basis']}',
                    style: Theme.of(context).textTheme.bodySmall),
              ),
          ],
        ),
      ),
    );
  }

  Widget _chip(String label, Color? color) => Chip(
        visualDensity: VisualDensity.compact,
        label: Text(label, style: const TextStyle(fontSize: 10)),
        backgroundColor: color?.withValues(alpha: 0.12),
      );

  Future<void> _editRights(
      AppState state, Map<String, dynamic> source) async {
    const statuses = [
      'USER_OWNED',
      'LICENSED',
      'PUBLIC_DOMAIN',
      'PERMISSION_REQUIRED',
      'RESTRICTED',
      'UNKNOWN',
    ];
    final basis = TextEditingController(
        text: source['rights_basis']?.toString() ?? '');
    var selected = statuses.contains(source['rights_status'])
        ? source['rights_status'] as String
        : 'UNKNOWN';
    final saved = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => StatefulBuilder(
        builder: (dialogContext, setDialogState) => AlertDialog(
          title: const Text('Usage rights'),
          content: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                'Publicly accessible is not free to reuse. Record the basis '
                'for your classification; NoClip does not determine licences '
                'for you.',
                style: TextStyle(fontSize: 12),
              ),
              const SizedBox(height: 12),
              DropdownButtonFormField<String>(
                key: const Key('researchRightsPicker'),
                initialValue: selected,
                items: [
                  for (final value in statuses)
                    DropdownMenuItem(value: value, child: Text(value)),
                ],
                onChanged: (value) => setDialogState(
                    () => selected = value ?? 'UNKNOWN'),
              ),
              const SizedBox(height: 12),
              TextField(
                controller: basis,
                maxLines: 2,
                decoration: const InputDecoration(
                    labelText: 'Rights basis (licence, permission, ownership)'),
              ),
            ],
          ),
          actions: [
            TextButton(
                onPressed: () => Navigator.pop(dialogContext, false),
                child: const Text('Cancel')),
            FilledButton(
              key: const Key('researchRightsSave'),
              onPressed: () => Navigator.pop(dialogContext, true),
              child: const Text('Save'),
            ),
          ],
        ),
      ),
    );
    if (saved == true) {
      await state.updateResearchItem(_projectId!, 'sources',
          source['id'].toString(), {
        'rights_status': selected,
        'rights_basis': basis.text.trim(),
      });
    }
  }

  Future<void> _inspectSource(
      AppState state, Map<String, dynamic> source) async {
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text(source['title']?.toString() ?? 'Source'),
        content: SizedBox(
          width: 700,
          height: 480,
          child: _SourceInspector(
            state: state,
            projectId: _projectId!,
            source: source,
          ),
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(dialogContext),
              child: const Text('Close')),
        ],
      ),
    );
  }

  Future<void> _addSourceDialog(AppState state) async {
    final url = TextEditingController();
    final title = TextEditingController();
    final saved = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: const Text('Add source'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            TextField(
              key: const Key('researchSourceUrl'),
              controller: url,
              autofocus: true,
              decoration: const InputDecoration(
                  labelText: 'https://… (original URL)'),
            ),
            const SizedBox(height: 8),
            TextField(
              key: const Key('researchSourceTitle'),
              controller: title,
              decoration: const InputDecoration(labelText: 'Title (optional)'),
            ),
            const SizedBox(height: 8),
            const Text(
              'The URL is validated but not fetched here. Retrieval is a '
              'separate action.',
              style: TextStyle(fontSize: 11),
            ),
          ],
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(dialogContext, false),
              child: const Text('Cancel')),
          FilledButton(
            key: const Key('researchSourceSave'),
            onPressed: () => Navigator.pop(dialogContext, true),
            child: const Text('Save source'),
          ),
        ],
      ),
    );
    if (saved == true) {
      await state.saveResearchSource(_projectId!, {
        'url': url.text.trim(),
        'title': title.text.trim(),
        'rights_status': 'UNKNOWN',
        'source_type': 'other',
      });
    }
  }

  // ------------------------------------------------------------- evidence
  Widget _evidenceTab(AppState state, ProjectResearch? doc) {
    final evidence = doc?.evidence ?? const <Map<String, dynamic>>[];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          children: [
            Expanded(
              child: Text('${evidence.length} claim(s)',
                  style: Theme.of(context).textTheme.titleSmall),
            ),
            OutlinedButton.icon(
              key: const Key('researchAddEvidence'),
              onPressed: () => _addEvidenceDialog(state),
              icon: const Icon(Icons.add, size: 16),
              label: const Text('Add claim'),
            ),
          ],
        ),
        const SizedBox(height: 8),
        if (evidence.isEmpty)
          const SizedBox(
            height: 220,
            child: EmptyState(
              icon: Icons.fact_check_outlined,
              title: 'No evidence recorded',
              message: 'A claim is not verified because a model wrote it. '
                  'Attach exact excerpts from saved sources, then choose a '
                  'verification state. Quotes are checked against retrieved '
                  'page text.',
            ),
          )
        else
          for (final item in evidence) _evidenceCard(state, item),
      ],
    );
  }

  Widget _evidenceCard(AppState state, Map<String, dynamic> item) {
    final verification = item['verification']?.toString() ?? 'UNVERIFIED';
    final sourceIds =
        ((item['source_ids'] as List?) ?? const []).map((e) => e.toString()).toList();
    final quoteVerified = item['quote_verified'] == true;
    final color = switch (verification) {
      'SUPPORTED' || 'CORROBORATED' => Colors.green,
      'CONFLICTED' => Colors.orange,
      'REJECTED' => Colors.red,
      'OUTDATED' => Colors.blueGrey,
      _ => null,
    };
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(item['claim']?.toString() ?? '',
                      style: const TextStyle(fontWeight: FontWeight.w600)),
                ),
                _chip('$verification · ${item['confidence'] ?? 'low'}', color),
                PopupMenuButton<String>(
                  key: Key('researchEvidenceMenu_${item['id']}'),
                  onSelected: (action) async {
                    switch (action) {
                      case 'verify':
                        await _verifyEvidenceDialog(state, item);
                      case 'delete':
                        await state.deleteResearchItem(
                            _projectId!, 'evidence', item['id'].toString());
                    }
                  },
                  itemBuilder: (_) => const [
                    PopupMenuItem(
                        value: 'verify', child: Text('Change verification…')),
                    PopupMenuItem(value: 'delete', child: Text('Delete')),
                  ],
                ),
              ],
            ),
            if ((item['quote']?.toString() ?? '').isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 6),
                child: Text('“${item['quote']}”',
                    style: const TextStyle(fontStyle: FontStyle.italic)),
              ),
            const SizedBox(height: 4),
            Text(
              'Sources: ${sourceIds.isEmpty ? "none attached" : sourceIds.join(", ")}'
              ' · quote ${quoteVerified ? "verified in stored text" : "not verified against retrieved text"}',
              style: Theme.of(context).textTheme.bodySmall,
            ),
            if ((item['conflicts'] as List?)?.isNotEmpty == true)
              Text('Conflicts: ${(item['conflicts'] as List).join("; ")}',
                  style: TextStyle(
                      fontSize: 12, color: Theme.of(context).colorScheme.error)),
            if ((item['reviewer_notes']?.toString() ?? '').isNotEmpty)
              Text('Notes: ${item['reviewer_notes']}',
                  style: Theme.of(context).textTheme.bodySmall),
            if (item['origin'] == 'extraction')
              Text('Extracted sentence — not verified.',
                  style: Theme.of(context).textTheme.bodySmall),
          ],
        ),
      ),
    );
  }

  Future<void> _addEvidenceDialog(AppState state,
      {Map<String, dynamic>? initial}) async {
    final claim = TextEditingController(text: initial?['claim']?.toString());
    final quote = TextEditingController(text: initial?['quote']?.toString());
    final notes =
        TextEditingController(text: initial?['reviewer_notes']?.toString());
    final conflicts = TextEditingController(
        text: (initial?['conflicts'] as List?)?.join('; ') ?? '');
    final sources = (_doc?.sources ?? const <Map<String, dynamic>>[]);
    final selected = <String>{
      ...((initial?['source_ids'] as List?) ?? const []).map((e) => e.toString())
    };
    var verification = initial?['verification']?.toString() ?? 'UNVERIFIED';
    var confidence = initial?['confidence']?.toString() ?? 'low';

    final saved = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => StatefulBuilder(
        builder: (dialogContext, setDialogState) => AlertDialog(
          title: Text(initial == null ? 'Add claim' : 'Evidence'),
          content: SizedBox(
            width: 620,
            child: SingleChildScrollView(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  TextField(
                    key: const Key('researchClaimField'),
                    controller: claim,
                    maxLines: 2,
                    decoration:
                        const InputDecoration(labelText: 'Claim (required)'),
                  ),
                  const SizedBox(height: 8),
                  TextField(
                    key: const Key('researchQuoteField'),
                    controller: quote,
                    maxLines: 3,
                    decoration: const InputDecoration(
                        labelText:
                            'Exact supporting excerpt (checked against stored page text)'),
                  ),
                  const SizedBox(height: 8),
                  DropdownButtonFormField<String>(
                    key: const Key('researchVerificationPicker'),
                    initialValue: verification,
                    decoration:
                        const InputDecoration(labelText: 'Verification'),
                    items: const [
                      'UNVERIFIED',
                      'SUPPORTED',
                      'CORROBORATED',
                      'CONFLICTED',
                      'OUTDATED',
                      'REJECTED',
                    ]
                        .map((v) =>
                            DropdownMenuItem(value: v, child: Text(v)))
                        .toList(),
                    onChanged: (value) =>
                        setDialogState(() => verification = value ?? 'UNVERIFIED'),
                  ),
                  const SizedBox(height: 8),
                  DropdownButtonFormField<String>(
                    initialValue: confidence,
                    decoration: const InputDecoration(labelText: 'Confidence'),
                    items: const ['low', 'medium', 'high']
                        .map((v) =>
                            DropdownMenuItem(value: v, child: Text(v)))
                        .toList(),
                    onChanged: (value) =>
                        setDialogState(() => confidence = value ?? 'low'),
                  ),
                  const SizedBox(height: 8),
                  const Text('Supporting sources',
                      style: TextStyle(fontWeight: FontWeight.w600)),
                  if (sources.isEmpty)
                    const Text('No saved sources yet. A claim can be recorded '
                        'without one, but it stays unverified.')
                  else
                    for (final source in sources)
                      CheckboxListTile(
                        key: Key('researchSource_${source['id']}'),
                        dense: true,
                        contentPadding: EdgeInsets.zero,
                        value: selected.contains(source['id'].toString()),
                        title: Text(
                            source['title']?.toString() ??
                                source['url'].toString(),
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis),
                        onChanged: (checked) => setDialogState(() {
                          final id = source['id'].toString();
                          if (checked == true) {
                            selected.add(id);
                          } else {
                            selected.remove(id);
                          }
                        }),
                      ),
                  const SizedBox(height: 8),
                  TextField(
                    controller: conflicts,
                    decoration: const InputDecoration(
                        labelText: 'Conflicting evidence (separate with ;)'),
                  ),
                  TextField(
                    controller: notes,
                    maxLines: 2,
                    decoration:
                        const InputDecoration(labelText: 'Reviewer notes'),
                  ),
                ],
              ),
            ),
          ),
          actions: [
            TextButton(
                onPressed: () => Navigator.pop(dialogContext, false),
                child: const Text('Cancel')),
            FilledButton(
              key: const Key('researchEvidenceSave'),
              onPressed: () => Navigator.pop(dialogContext, true),
              child: const Text('Save'),
            ),
          ],
        ),
      ),
    );
    if (saved == true) {
      final payload = <String, dynamic>{
        'claim': claim.text.trim(),
        'quote': quote.text.trim(),
        'source_ids': selected.toList(),
        'verification': verification,
        'confidence': confidence,
        'reviewer_notes': notes.text.trim(),
        'conflicts': conflicts.text
            .split(';')
            .map((e) => e.trim())
            .where((e) => e.isNotEmpty)
            .toList(),
      };
      if (initial == null) {
        await state.addResearchItem(_projectId!, 'evidence', payload);
      } else {
        await state.updateResearchItem(
            _projectId!, 'evidence', initial['id'].toString(), payload);
      }
    }

  }

  Future<void> _verifyEvidenceDialog(
      AppState state, Map<String, dynamic> item) async {
    var verification = item['verification']?.toString() ?? 'UNVERIFIED';
    final notes =
        TextEditingController(text: item['reviewer_notes']?.toString() ?? '');
    final saved = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => StatefulBuilder(
        builder: (dialogContext, setDialogState) => AlertDialog(
          title: const Text('Verification'),
          content: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              DropdownButtonFormField<String>(
                key: const Key('researchVerificationPicker'),
                initialValue: verification,
                items: const [
                  'UNVERIFIED',
                  'SUPPORTED',
                  'CORROBORATED',
                  'CONFLICTED',
                  'OUTDATED',
                  'REJECTED',
                ]
                    .map((v) => DropdownMenuItem(value: v, child: Text(v)))
                    .toList(),
                onChanged: (value) => setDialogState(
                    () => verification = value ?? 'UNVERIFIED'),
              ),
              const SizedBox(height: 8),
              TextField(
                controller: notes,
                maxLines: 2,
                decoration:
                    const InputDecoration(labelText: 'Reviewer notes'),
              ),
              const SizedBox(height: 8),
              const Text(
                'One source does not make a claim true. Use CORROBORATED only '
                'when independent sources agree.',
                style: TextStyle(fontSize: 11),
              ),
            ],
          ),
          actions: [
            TextButton(
                onPressed: () => Navigator.pop(dialogContext, false),
                child: const Text('Cancel')),
            FilledButton(
              key: const Key('researchVerifySave'),
              onPressed: () => Navigator.pop(dialogContext, true),
              child: const Text('Save'),
            ),
          ],
        ),
      ),
    );
    if (saved == true) {
      await state.updateResearchItem(
          _projectId!, 'evidence', item['id'].toString(), {
        'verification': verification,
        'reviewer_notes': notes.text.trim(),
      });
    }
  }

  // -------------------------------------------------------------- reports
  Widget _reportsTab(AppState state, ProjectResearch? doc) {
    final reports = (doc?.reports ?? const [])
        .map(ResearchReport.fromJson)
        .toList()
        .reversed
        .toList();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          children: [
            Expanded(
              child: Text('${reports.length} report(s)',
                  style: Theme.of(context).textTheme.titleSmall),
            ),
            FilledButton.icon(
              key: const Key('researchGenerateReport'),
              onPressed: _busy ? null : () => _generateReport(state),
              icon: const Icon(Icons.description, size: 16),
              label: const Text('Generate report'),
            ),
          ],
        ),
        const SizedBox(height: 8),
        if (reports.isEmpty)
          const SizedBox(
            height: 220,
            child: EmptyState(
              icon: Icons.description_outlined,
              title: 'No reports yet',
              message: 'A report is generated from saved sources and evidence. '
                  'It preserves references and says what is unverified; it is '
                  'never presented as an independent fact-check.',
            ),
          )
        else
          for (final report in reports) _reportCard(state, report),
      ],
    );
  }

  Future<void> _generateReport(AppState state) async {
    final projectId = _projectId;
    if (projectId == null) return;
    setState(() => _busy = true);
    await state.generateResearchReport(projectId);
    if (mounted) setState(() => _busy = false);
  }

  Widget _reportCard(AppState state, ResearchReport report) {
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      child: ListTile(
        title: Text(report.title),
        subtitle: Text(
            '${report.status} · generated by ${report.generatedBy} · '
            '${(report.sections['sources'] as List?)?.length ?? 0} source(s) · '
            '${(report.sections['claims'] as List?)?.length ?? 0} claim(s)'),
        trailing: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            if (!report.approved)
              TextButton(
                key: Key('researchApprove_${report.id}'),
                onPressed: () => state.updateResearchItem(
                    _projectId!, 'reports', report.id, {'status': 'approved'}),
                child: const Text('Approve'),
              ),
            IconButton(
              tooltip: 'Open report',
              key: Key('researchOpenReport_${report.id}'),
              onPressed: () => _openReport(report),
              icon: const Icon(Icons.article_outlined),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _openReport(ResearchReport report) async {
    await showDialog<void>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text(report.title),
        content: SizedBox(
          width: 760,
          height: 540,
          child: ListView(
            children: [
              Text(
                'Generated (${report.generatedBy}). Not independently '
                'fact-checked. References point at records in this project.',
                style: TextStyle(
                    fontSize: 12,
                    color: Theme.of(dialogContext).colorScheme.error),
              ),
              const SizedBox(height: 8),
              for (final warning in report.warnings)
                Padding(
                  padding: const EdgeInsets.only(bottom: 4),
                  child: Text('Warning: $warning',
                      style: const TextStyle(fontSize: 12)),
                ),
              for (final section in const [
                'overview',
                'key_findings',
                'claims',
                'supporting_evidence',
                'conflicts',
                'statistics',
                'sources',
                'unverified',
                'content_opportunities',
                'limitations',
              ])
                _reportSection(section, report.sections[section]),
            ],
          ),
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(dialogContext),
              child: const Text('Close')),
        ],
      ),
    );
  }

  Widget _reportSection(String name, dynamic value) {
    return Padding(
      padding: const EdgeInsets.only(top: 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(_pretty(name),
              style: Theme.of(context)
                  .textTheme
                  .titleSmall
                  ?.copyWith(fontWeight: FontWeight.w700)),
          const SizedBox(height: 4),
          _reportValue(value),
        ],
      ),
    );
  }

  Widget _reportValue(dynamic value) {
    if (value == null) {
      return const Text('Not available.', style: TextStyle(fontSize: 12));
    }
    if (value is String || value is num || value is bool) {
      return SelectableText(value.toString(),
          style: const TextStyle(fontSize: 12));
    }
    if (value is List) {
      if (value.isEmpty) {
        return const Text('None recorded.', style: TextStyle(fontSize: 12));
      }
      return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          for (final item in value)
            Padding(
              padding: const EdgeInsets.only(left: 8, bottom: 6),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Text('• ', style: TextStyle(fontSize: 12)),
                  Expanded(child: _reportValue(item)),
                ],
              ),
            ),
        ],
      );
    }
    if (value is Map) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          for (final entry in value.entries)
            Padding(
              padding: const EdgeInsets.only(bottom: 2),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  SizedBox(
                    width: 170,
                    child: Text(_pretty(entry.key.toString()),
                        style: const TextStyle(fontSize: 11)),
                  ),
                  Expanded(child: _reportValue(entry.value)),
                ],
              ),
            ),
        ],
      );
    }
    return Text(value.toString(), style: const TextStyle(fontSize: 12));
  }

  // ----------------------------------------------------------------- ideas
  Widget _ideasTab(AppState state, ProjectResearch? doc) {
    final ideas = doc?.ideas ?? const <Map<String, dynamic>>[];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          children: [
            Expanded(
              child: Text('${ideas.length} saved idea(s)',
                  style: Theme.of(context).textTheme.titleSmall),
            ),
            OutlinedButton.icon(
              key: const Key('researchSuggestIdeas'),
              onPressed: _busy ? null : () => _suggestIdeas(state),
              icon: const Icon(Icons.lightbulb_outline, size: 16),
              label: const Text('Suggest ideas'),
            ),
          ],
        ),
        const SizedBox(height: 8),
        if (ideas.isEmpty && _suggestions.isEmpty)
          const SizedBox(
            height: 220,
            child: EmptyState(
              icon: Icons.lightbulb_outline,
              title: 'No content ideas yet',
              message: 'Ideas are built from saved topics, supported claims and '
                  'research gaps. NoClip does not predict views or virality.',
            ),
          ),
        for (final idea in ideas) _savedIdea(idea),
        if (_suggestions.isNotEmpty) ...[
          const SizedBox(height: 12),
          Text('Suggestions (not saved)',
              style: Theme.of(context).textTheme.titleSmall),
          const SizedBox(height: 4),
          const Text(
            'Derived from this project’s records. No engagement or trend '
            'metric is estimated.',
            style: TextStyle(fontSize: 11),
          ),
          const SizedBox(height: 8),
          for (final proposal in _suggestions) _suggestionCard(state, proposal),
        ],
      ],
    );
  }

  Widget _savedIdea(Map<String, dynamic> idea) {
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      child: ListTile(
        title: Text(idea['title']?.toString() ?? ''),
        subtitle: Text([
          if ((idea['angle']?.toString() ?? '').isNotEmpty)
            idea['angle'].toString(),
          if ((idea['missing_info']?.toString() ?? '').isNotEmpty)
            'Missing: ${idea['missing_info']}',
          if ((idea['completeness']?.toString() ?? '').isNotEmpty)
            'Completeness: ${idea['completeness']}',
        ].join(' · ')),
      ),
    );
  }

  Widget _suggestionCard(AppState state, Map<String, dynamic> proposal) {
    final missing =
        ((proposal['missing_information'] as List?) ?? const []).join('; ');
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(proposal['title']?.toString() ?? '',
                      style: const TextStyle(fontWeight: FontWeight.w600)),
                ),
                TextButton(
                  key: Key('researchSaveIdea_${proposal['title']}'),
                  onPressed: () => _saveIdea(state, proposal),
                  child: const Text('Save idea'),
                ),
              ],
            ),
            Text(proposal['angle']?.toString() ?? '',
                style: Theme.of(context).textTheme.bodySmall),
            const SizedBox(height: 4),
            Text('Why: ${proposal['why'] ?? ''}',
                style: Theme.of(context).textTheme.bodySmall),
            Text('Missing: ${missing.isEmpty ? "none identified" : missing}',
                style: Theme.of(context).textTheme.bodySmall),
            Text('Completeness: ${proposal['completeness'] ?? 'thin'}',
                style: Theme.of(context).textTheme.bodySmall),
          ],
        ),
      ),
    );
  }

  Future<void> _suggestIdeas(AppState state) async {
    final projectId = _projectId;
    if (projectId == null) return;
    setState(() => _busy = true);
    final proposals = await state.suggestResearchIdeas(projectId);
    if (mounted) {
      setState(() {
        _suggestions = proposals ?? const [];
        _busy = false;
      });
    }
  }

  Future<void> _saveIdea(AppState state, Map<String, dynamic> proposal) async {
    final saved = await state.addResearchItem(_projectId!, 'ideas', {
      'title': proposal['title']?.toString() ?? '',
      'angle': proposal['angle']?.toString() ?? '',
      'rationale': proposal['why']?.toString() ?? '',
      'source_ids': proposal['source_ids'] ?? const [],
      'evidence_ids': proposal['evidence_ids'] ?? const [],
      'missing_info':
          ((proposal['missing_information'] as List?) ?? const []).join('; '),
      'completeness': proposal['completeness'] ?? '',
      'origin': 'generated',
    });
    if (saved && mounted) {
      setState(() {
        _suggestions = _suggestions
            .where((p) => p['title'] != proposal['title'])
            .toList();
      });
    }
  }

  String _capLabel(String capability) => _capLabels[capability] ?? capability;

  String _pretty(String key) => key
      .replaceAll('_', ' ')
      .replaceFirstMapped(RegExp(r'^.'), (m) => m.group(0)!.toUpperCase());
}

const _capLabels = {
  'web_search': 'Web search',
  'news_search': 'News / articles',
  'video_search': 'Video discovery',
  'page_retrieval': 'Page retrieval',
  'metadata': 'Metadata',
};

/// Read-only inspector: metadata, provenance, retrieved excerpt and the
/// exact-sentence claim candidates from the stored text.
class _SourceInspector extends StatefulWidget {
  const _SourceInspector({
    required this.state,
    required this.projectId,
    required this.source,
  });

  final AppState state;
  final String projectId;
  final Map<String, dynamic> source;

  @override
  State<_SourceInspector> createState() => _SourceInspectorState();
}

class _SourceInspectorState extends State<_SourceInspector> {
  List<Map<String, dynamic>>? _claims;
  bool _loading = false;

  @override
  Widget build(BuildContext context) {
    final source = widget.source;
    final metadata = Map<String, dynamic>.from(
        source['metadata'] as Map? ?? const {});
    return ListView(
      children: [
        KeyValueRow(keyLabel: 'Original URL', value: source['url']?.toString() ?? ''),
        if ((source['canonical_url']?.toString() ?? '').isNotEmpty)
          KeyValueRow(
              keyLabel: 'Canonical URL', value: source['canonical_url'].toString()),
        KeyValueRow(keyLabel: 'Publisher', value: source['publisher']?.toString() ?? 'unavailable'),
        KeyValueRow(keyLabel: 'Author', value: source['author']?.toString() ?? 'unavailable'),
        KeyValueRow(keyLabel: 'Published', value: source['published_at']?.toString() ?? 'unavailable'),
        KeyValueRow(keyLabel: 'Retrieved', value: source['retrieved_at']?.toString() ?? 'never'),
        KeyValueRow(keyLabel: 'Provider', value: source['provider']?.toString() ?? 'manual'),
        KeyValueRow(keyLabel: 'Rights', value: source['rights_status']?.toString() ?? 'UNKNOWN'),
        KeyValueRow(keyLabel: 'Rights basis', value: source['rights_basis']?.toString() ?? 'not recorded'),
        KeyValueRow(keyLabel: 'Review', value: source['review_status']?.toString() ?? 'pending'),
        KeyValueRow(keyLabel: 'Retrieval', value: source['retrieval_status']?.toString() ?? 'not_fetched'),
        if (metadata.isNotEmpty)
          KeyValueRow(keyLabel: 'Metadata', value: metadata.toString(), mono: true),
        const SizedBox(height: 12),
        Row(
          children: [
            const Expanded(
              child: Text('Retrieved excerpt (untrusted text)',
                  style: TextStyle(fontWeight: FontWeight.w600)),
            ),
            OutlinedButton(
              key: const Key('researchExtractClaims'),
              onPressed: _loading || !(source['retrieved_text']?.toString().isNotEmpty ?? false)
                  ? null
                  : _extract,
              child: const Text('Extract claim candidates'),
            ),
          ],
        ),
        const SizedBox(height: 4),
        SelectableText(
          (source['retrieved_text']?.toString().isNotEmpty ?? false)
              ? source['retrieved_text'].toString()
              : 'Not retrieved yet. Use “Retrieve page” to store metadata and '
                  'text; claims are only extracted from stored text.',
          style: const TextStyle(fontSize: 12),
        ),
        if (_claims != null) ...[
          const SizedBox(height: 12),
          Text('${_claims!.length} candidate(s) — exact sentences, unverified',
              style: const TextStyle(fontWeight: FontWeight.w600)),
          for (final claim in _claims!)
            Card(
              margin: const EdgeInsets.only(top: 6),
              child: ListTile(
                dense: true,
                title: Text(claim['claim']?.toString() ?? '',
                    style: const TextStyle(fontSize: 12)),
                subtitle: const Text('UNVERIFIED · extraction'),
                trailing: TextButton(
                  key: Key('researchSaveClaim_${claim['claim']}'),
                  onPressed: () => _save(claim),
                  child: const Text('Add'),
                ),
              ),
            ),
        ],
      ],
    );
  }

  Future<void> _extract() async {
    setState(() => _loading = true);
    final claims = await widget.state.extractResearchClaims(
        widget.projectId, widget.source['id'].toString());
    if (mounted) {
      setState(() {
        _claims = claims;
        _loading = false;
      });
    }
  }

  Future<void> _save(Map<String, dynamic> claim) async {
    final ok = await widget.state.addResearchItem(
        widget.projectId, 'evidence', {
      'claim': claim['claim'],
      'quote': claim['quote'],
      'source_ids': claim['source_ids'],
      'source_published_at': claim['source_published_at'],
      'location': claim['location'],
      'verification': 'UNVERIFIED',
      'confidence': 'low',
      'origin': 'extraction',
    });
    if (ok && mounted) {
      setState(() {
        _claims = _claims
            ?.where((c) => c['claim'] != claim['claim'])
            .toList();
      });
    }
  }
}

