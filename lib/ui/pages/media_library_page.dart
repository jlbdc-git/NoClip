import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../state/app_state.dart';
import 'project_detail_page.dart';
import '../widgets/common.dart';

class MediaLibraryPage extends StatefulWidget {
  const MediaLibraryPage({super.key});

  @override
  State<MediaLibraryPage> createState() => _MediaLibraryPageState();
}

class _MediaLibraryPageState extends State<MediaLibraryPage> {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      context.read<AppState>().loadMediaLibrary();
    });
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    return Scaffold(
      appBar: AppBar(
        title: const Text('Media Library'),
        actions: [
          IconButton(
            tooltip: 'Refresh',
            onPressed: () => state.loadMediaLibrary(),
            icon: const Icon(Icons.refresh),
          ),
          const SizedBox(width: 8),
        ],
      ),
      body: state.mediaLibrary.isEmpty
          ? EmptyState(
              icon: Icons.video_library_outlined,
              title: 'No imported media',
              message:
                  'Imported videos appear here with their analysis results and transcription status. Open a project and import a video to begin.',
            )
          : ListView.builder(
              padding: const EdgeInsets.all(16),
              itemCount: state.mediaLibrary.length,
              itemBuilder: (context, index) {
                final item = state.mediaLibrary[index];
                final video = item.source.video;
                return Card(
                  child: ListTile(
                    leading: const Icon(Icons.video_file_outlined),
                    title: Text(item.source.filename,
                        overflow: TextOverflow.ellipsis),
                    subtitle: Text(
                      [
                        'project: ${item.projectName}',
                        if (item.source.durationS != null)
                          '${item.source.durationS!.toStringAsFixed(0)} s',
                        if (video?['width'] != null)
                          '${video!['width']}×${video['height']}',
                        if (item.source.sizeBytes != null)
                          formatBytes(item.source.sizeBytes),
                        if (!item.source.hasAudio) 'NO AUDIO',
                      ].join(' · '),
                    ),
                    trailing: _transcriptChip(context, item.transcriptStatus),
                    onTap: () => Navigator.push(
                      context,
                      MaterialPageRoute<void>(
                        builder: (_) => ProjectDetailPage(projectId: item.projectId),
                      ),
                    ),
                  ),
                );
              },
            ),
    );
  }

  Widget _transcriptChip(BuildContext context, String? status) {
    final color = switch (status) {
      'ready' => Colors.green,
      'processing' => Colors.orange,
      'error' => Theme.of(context).colorScheme.error,
      'cancelled' => Colors.orange,
      _ => Colors.blueGrey,
    };
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.15),
        borderRadius: BorderRadius.circular(10),
      ),
      child: Text(
        'transcript: ${status ?? "none"}',
        style: Theme.of(context)
            .textTheme
            .labelSmall
            ?.copyWith(color: color),
      ),
    );
  }
}
