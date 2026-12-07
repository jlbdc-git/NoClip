import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../models/models.dart';
import '../../state/app_state.dart';
import 'project_detail_page.dart';
import '../widgets/common.dart';

class ProjectsPage extends StatelessWidget {
  const ProjectsPage({super.key});

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    return Scaffold(
      appBar: AppBar(
        title: const Text('Projects'),
        actions: [
          IconButton(
            tooltip: 'Refresh',
            onPressed: () => state.refreshProjects(),
            icon: const Icon(Icons.refresh),
          ),
          IconButton(
            tooltip: 'Open projects folder',
            onPressed: () => state.openFolder('projects'),
            icon: const Icon(Icons.open_in_new),
          ),
          IconButton(
            key: const Key('projectImport'),
            tooltip: 'Restore a project backup',
            onPressed: state.importingProject
                ? null
                : () => _importProject(context, state),
            icon: const Icon(Icons.settings_backup_restore),
          ),
          const SizedBox(width: 8),
          FilledButton.icon(
            onPressed: state.creatingProject
                ? null
                : () => _showCreateDialog(context, state),
            icon: const Icon(Icons.add),
            label: const Text('New project'),
          ),
          const SizedBox(width: 16),
        ],
      ),
      floatingActionButton: FloatingActionButton.extended(
        onPressed: state.creatingProject
            ? null
            : () => _showCreateDialog(context, state),
        icon: const Icon(Icons.add),
        label: const Text('New project'),
      ),
      body: _buildBody(context, state),
    );
  }

  Widget _buildBody(BuildContext context, AppState state) {
    if (state.projects.isEmpty) {
      return EmptyState(
        icon: Icons.folder_open,
        title: 'No projects yet',
        message: 'A project holds one source video and everything produced from it: transcript, clips, renders and review state. Create one, or restore a .noclip.zip backup.',
        action: Wrap(
          spacing: 12,
          children: [
            FilledButton.icon(
              onPressed: state.creatingProject
                  ? null
                  : () => _showCreateDialog(context, state),
              icon: const Icon(Icons.add),
              label: const Text('Create your first project'),
            ),
            OutlinedButton.icon(
              onPressed: state.importingProject
                  ? null
                  : () => _importProject(context, state),
              icon: const Icon(Icons.settings_backup_restore),
              label: const Text('Restore backup'),
            ),
          ],
        ),
      );
    }
    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: state.projects.length,
      itemBuilder: (context, index) {
        final project = state.projects[index];
        return _ProjectCard(
          project: project,
          onDelete: () => _confirmDelete(context, state, project),
          onExport: project.isCorrupt
              ? null
              : () => _exportProject(context, state, project),
          onReveal: project.isCorrupt
              ? null
              : () async {
                  final found = await state.locateProject(project);
                  if (found == null) return;
                  if (!context.mounted) return;
                  if (!found.exists) {
                    ScaffoldMessenger.of(context).showSnackBar(
                      SnackBar(
                        content: Text(
                          'The project folder is missing on disk:\n${found.path}',
                        ),
                      ),
                    );
                    return;
                  }
                  await state.revealProject(project);
                },
          onArchive: project.isCorrupt || project.isArchived
              ? null
              : () => state.archiveProject(project),
          onRestore: project.isArchived
              ? () => state.restoreProject(project)
              : null,
          onOpen: project.isCorrupt
              ? null
              : () => Navigator.push(
                  context,
                  MaterialPageRoute<void>(
                    builder: (_) => ProjectDetailPage(projectId: project.id),
                  ),
                ),
        );
      },
    );
  }

  Future<void> _showCreateDialog(BuildContext context, AppState state) async {
    final controller = TextEditingController();
    final formKey = GlobalKey<FormState>();
    final created = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Create project'),
        content: Form(
          key: formKey,
          child: TextFormField(
            controller: controller,
            autofocus: true,
            decoration: const InputDecoration(
              labelText: 'Project name',
              hintText: 'e.g. Podcast Ep. 42',
            ),
            validator: (value) =>
                (value == null || value.trim().isEmpty) ? 'Enter a name' : null,
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () {
              if (formKey.currentState?.validate() ?? false) {
                Navigator.pop(context, true);
              }
            },
            child: const Text('Create'),
          ),
        ],
      ),
    );
    if (created == true) {
      await state.createProject(controller.text.trim());
    }
  }

  Future<void> _exportProject(
    BuildContext context,
    AppState state,
    ProjectSummary project,
  ) async {
    final destination = await FilePicker.getDirectoryPath(
      dialogTitle: 'Choose a folder for the project backup',
    );
    if (destination == null || destination.trim().isEmpty) return;
    final path = await state.exportProject(project, destination);
    if (!context.mounted) return;
    if (path != null) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('Project backup written to:\n$path')),
      );
    }
  }

  Future<void> _importProject(BuildContext context, AppState state) async {
    final picked = await FilePicker.pickFile(
      dialogTitle: 'Choose a NoClip project backup',
      type: FileType.custom,
      allowedExtensions: const ['zip'],
    );
    final path = picked?.path;
    if (path == null || path.trim().isEmpty) return;
    final name = await state.importProject(path);
    if (!context.mounted) return;
    if (name != null) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('Restored "$name".')),
      );
    }
  }

  Future<void> _confirmDelete(
    BuildContext context,
    AppState state,
    ProjectSummary project,
  ) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Delete project?'),
        content: Text(
          '"${project.name}" and everything it owns will be permanently '
          'deleted: the imported copy, transcript, rendered clips and edit '
          'cache. This cannot be undone.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('Cancel'),
          ),
          FilledButton(
            style: FilledButton.styleFrom(
              backgroundColor: Theme.of(context).colorScheme.error,
            ),
            onPressed: () => Navigator.pop(context, true),
            child: const Text('Delete permanently'),
          ),
        ],
      ),
    );
    if (confirmed == true) {
      await state.deleteProject(project);
    }
  }
}

class _ProjectCard extends StatelessWidget {
  const _ProjectCard({
    required this.project,
    required this.onDelete,
    this.onExport,
    this.onOpen,
    this.onArchive,
    this.onRestore,
    this.onReveal,
  });

  final ProjectSummary project;
  final VoidCallback onDelete;
  final VoidCallback? onExport;
  final VoidCallback? onOpen;
  final VoidCallback? onArchive;
  final VoidCallback? onRestore;
  final VoidCallback? onReveal;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Card(
      margin: const EdgeInsets.only(bottom: 10),
      child: ListTile(
        key: ValueKey('projectOpen_${project.id}'),
        onTap: onOpen,
        leading: project.isCorrupt
            ? Icon(Icons.warning_amber, color: scheme.error)
            : const Icon(Icons.folder_outlined),
        title: Text(project.name, overflow: TextOverflow.ellipsis),
        subtitle: project.isCorrupt
            ? Text(
                'Unreadable: ${project.error ?? "project.json missing or corrupt"}',
                style: TextStyle(color: scheme.error),
              )
            : Text(
                '${project.status} · created ${_shortDate(project.createdAt)}'
                '${project.notes.isEmpty ? "" : " · ${project.notes}"}',
                overflow: TextOverflow.ellipsis,
              ),
        trailing: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            if (!project.isCorrupt) _statusChip(context, project.status),
            if (onExport != null)
              IconButton(
                key: ValueKey('projectExport_${project.id}'),
                tooltip: 'Export a restorable project backup',
                onPressed: onExport,
                icon: const Icon(Icons.save_alt_outlined),
              ),
            if (onReveal != null)
              IconButton(
                tooltip: 'Show project folder in Explorer',
                onPressed: onReveal,
                icon: const Icon(Icons.folder_open_outlined),
              ),
            if (onArchive != null)
              IconButton(
                tooltip: 'Archive (keeps every file)',
                onPressed: onArchive,
                icon: const Icon(Icons.archive_outlined),
              ),
            if (onRestore != null)
              IconButton(
                tooltip: 'Restore to the active list',
                onPressed: onRestore,
                icon: const Icon(Icons.unarchive_outlined),
              ),
            IconButton(
              tooltip: 'Delete project',
              onPressed: onDelete,
              icon: const Icon(Icons.delete_outline),
            ),
          ],
        ),
      ),
    );
  }

  Widget _statusChip(BuildContext context, String status) {
    final color = switch (status) {
      'created' => Colors.blueGrey,
      'processing' => Colors.orange,
      'ready' => Colors.green,
      'error' => Theme.of(context).colorScheme.error,
      _ => Colors.blueGrey,
    };
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.15),
        borderRadius: BorderRadius.circular(10),
      ),
      child: Text(
        status,
        style: Theme.of(context).textTheme.labelSmall?.copyWith(color: color),
      ),
    );
  }

  String _shortDate(String iso) {
    return iso.length >= 16 ? iso.substring(0, 16).replaceFirst('T', ' ') : iso;
  }
}
