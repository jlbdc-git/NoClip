import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../models/models.dart';
import '../../state/app_state.dart';
import 'project_detail_page.dart';
import '../widgets/common.dart';

/// AI Clip Finder (Phase 3): entry point listing projects and their clip
/// discovery status. Scores shown anywhere are an internal ranking, never a
/// virality guarantee.
class ClipFinderPage extends StatefulWidget {
  const ClipFinderPage({super.key});

  @override
  State<ClipFinderPage> createState() => _ClipFinderPageState();
}

class _ClipFinderPageState extends State<ClipFinderPage> {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final state = context.read<AppState>();
      state.refreshProjects();
      state.refreshLlmInfo();
    });
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final projects = state.projects.where((p) => !p.isCorrupt).toList();

    return Scaffold(
      appBar: AppBar(
        title: const Text('AI Clip Finder'),
        actions: [
          IconButton(
            tooltip: 'Refresh',
            onPressed: () => state.refreshProjects(),
            icon: const Icon(Icons.refresh),
          ),
          const SizedBox(width: 8),
        ],
      ),
      body: Column(
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 12, 16, 0),
            child: Row(
              children: [
                Expanded(
                  child: Text(
                    _llmNote(state.llmInfo),
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
                ),
              ],
            ),
          ),
          Expanded(
            child: projects.isEmpty
                ? const EmptyState(
                    icon: Icons.auto_awesome_outlined,
                    title: 'Nothing to find clips in yet',
                    message:
                        'Open a project, import a video and transcribe it. Clip discovery then splits the transcript at natural boundaries and ranks the candidates.',
                  )
                : ListView.builder(
                    padding: const EdgeInsets.all(16),
                    itemCount: projects.length,
                    itemBuilder: (context, index) {
                      final project = projects[index];
                      return Card(
                        child: ListTile(
                          leading: Icon(
                            Icons.auto_awesome_outlined,
                            color: project.clipsStatus == 'ready'
                                ? Theme.of(context).colorScheme.primary
                                : Theme.of(context).colorScheme.onSurfaceVariant,
                          ),
                          title: Text(project.name, overflow: TextOverflow.ellipsis),
                          subtitle: Text(
                            [
                              'transcript: ${project.transcriptStatus ?? "none"}',
                              'clips: ${project.clipsStatus ?? "not run"}',
                            ].join(' · '),
                          ),
                          trailing: project.clipsStatus == 'ready'
                              ? const Icon(Icons.chevron_right)
                              : null,
                          onTap: () => Navigator.push(
                            context,
                            MaterialPageRoute<void>(
                              builder: (_) => ProjectDetailPage(projectId: project.id),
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

  String _llmNote(LlmInfo? llm) {
    if (llm == null || !llm.importOk) {
      return 'AI scorer not installed - discovery uses the deterministic '
          'heuristic scorer. Install with: ${llm?.installHint ?? "python -m pip install -r engine/requirements-llm.txt"}';
    }
    if (!llm.ready) {
      return 'AI scorer ready to download the model (${(llm.expectedSizeBytes / 1024 / 1024).round()} MB, ${llm.licence}) on first use';
    }
    return 'AI scorer ready: ${llm.modelFile} (${llm.licence}, sha256 verified)';
  }
}
