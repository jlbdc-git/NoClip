import 'package:flutter/material.dart';

/// Placeholder for nav destinations that belong to later phases.
/// It states clearly that the feature is not implemented yet - no fake UI.
class LockedPage extends StatelessWidget {
  const LockedPage({super.key, required this.label, required this.phase});

  final String label;
  final int phase;

  static const _phaseSummaries = {
    2: 'Video import, media analysis, audio extraction, local Whisper '
        'transcription with timestamps, and a transcript viewer with '
        'click-to-seek navigation.',
    3: 'AI transcript analysis: hook/score candidate discovery, configurable '
        'scoring, duplicate filtering, and a candidate browser with '
        'Top 5/10/20/custom selection.',
    4: 'Automatic editing: 9:16 reframing with face/speaker tracking, burned-in '
        'captions, rendering and export at 1080x1920.',
    5: 'Lightweight editor (trim, split, crop, captions, undo/redo) plus the '
        'human review screen with approve/reject workflow.',
    6: 'Batch processing: job queue with pause/resume/cancel/retry, background '
        'processing and live resource monitoring.',
    7: 'Campaign profiles, compliance checks (PASSED/WARNING/FAILED/REVIEW), '
        'and content authorization tracking.',
    8: 'YouTube integration via official OAuth: connect account, upload with '
        'progress, private-by-default metadata, retries and the publishing queue.',
    9: 'Publishing modes (Safe / Semi-Automatic / Full Automation), scheduling, '
        'posting limits and safety interlocks. Automatic Posting defaults to OFF.',
    10: 'Local analytics dashboards, benchmarking, security hardening and the '
        'full end-to-end smoke test.',
    11: 'AI Explore will research and acquire approved source videos through '
        'the SourceProvider pipeline, then feed them into the same Clip '
        'Workflow. No unrestricted scraping is planned.',
    12: 'Ranking Studio will build ranking videos from a topic using the same '
        'clip discovery, editing, rendering and review infrastructure - not a '
        'second editing engine.',
  };

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: Text(label)),
      body: Center(
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 520),
          child: Card(
            child: Padding(
              padding: const EdgeInsets.all(24),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Icon(Icons.lock_outline,
                          color: Theme.of(context).colorScheme.primary),
                      const SizedBox(width: 10),
                      Text(
                        'Not implemented yet',
                        style: Theme.of(context).textTheme.titleMedium,
                      ),
                    ],
                  ),
                  const SizedBox(height: 8),
                  Text(
                    'This section arrives in Phase $phase of the development plan. '
                    'It is shown here so the final navigation is visible - '
                    'there is no simulated functionality behind it.',
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
                  const SizedBox(height: 12),
                  Text(
                    _phaseSummaries[phase] ?? 'Planned in a later phase.',
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}
