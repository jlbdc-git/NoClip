import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../models/models.dart';
import '../../state/app_state.dart';
import '../widgets/common.dart';

class DiagnosticsPage extends StatelessWidget {
  const DiagnosticsPage({super.key});

  static const _checkLabels = {
    'engine': 'Engine process',
    'python_deps': 'Python packages',
    'settings': 'Settings file',
    'structure': 'Workspace structure',
    'storage': 'Storage writable',
    'ffmpeg': 'FFmpeg present',
    'ffmpeg_functional': 'FFmpeg encode/probe',
    'gpu': 'GPU detection',
  };

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final report = state.diagnostics;

    return Scaffold(
      appBar: AppBar(
        title: const Text('Diagnostics'),
        actions: [
          Padding(
            padding: const EdgeInsets.only(right: 16),
            child: FilledButton.icon(
              onPressed: state.runningDiagnostics ? null : () => state.runDiagnostics(),
              icon: state.runningDiagnostics
                  ? const SizedBox(
                      width: 14,
                      height: 14,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    )
                  : const Icon(Icons.play_arrow),
              label: const Text('Run all checks'),
            ),
          ),
        ],
      ),
      body: _buildBody(context, state, report),
    );
  }

  Widget _buildBody(BuildContext context, AppState state, DiagReport? report) {
    if (state.runningDiagnostics && report == null) {
      return const Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            CircularProgressIndicator(),
            SizedBox(height: 12),
            Text('Running checks (includes a real FFmpeg encode)…'),
          ],
        ),
      );
    }
    if (report == null) {
      return EmptyState(
        icon: Icons.monitor_heart_outlined,
        title: 'No diagnostics yet',
        message:
            'Runs real checks only: engine version, Python packages, settings, workspace structure, storage writability, FFmpeg presence and a 1-second test encode, and GPU detection. Nothing is simulated.',
        action: FilledButton.icon(
          onPressed: () => state.runDiagnostics(),
          icon: const Icon(Icons.play_arrow),
          label: const Text('Run all checks'),
        ),
      );
    }

    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Row(
              children: [
                _SummaryPill(label: 'Pass', count: report.summary.pass, color: Colors.green),
                const SizedBox(width: 8),
                _SummaryPill(label: 'Warn', count: report.summary.warn, color: Colors.orange),
                const SizedBox(width: 8),
                _SummaryPill(label: 'Fail', count: report.summary.fail, color: Colors.red),
                const Spacer(),
                Text(
                  '${report.summary.elapsedMs} ms · ran ${report.ranAt}',
                  style: Theme.of(context).textTheme.bodySmall,
                ),
              ],
            ),
          ),
        ),
        const SizedBox(height: 8),
        for (final check in report.checks)
          _CheckTile(
            check: check,
            label: _checkLabels[check.name] ?? check.name,
            onRerun: () => state.runSingleCheck(check.name),
          ),
        const SizedBox(height: 24),
      ],
    );
  }
}

class _SummaryPill extends StatelessWidget {
  const _SummaryPill({required this.label, required this.count, required this.color});

  final String label;
  final int count;
  final Color color;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.15),
        borderRadius: BorderRadius.circular(12),
      ),
      child: Text(
        '$count $label',
        style: Theme.of(context)
            .textTheme
            .labelMedium
            ?.copyWith(color: color, fontWeight: FontWeight.w600),
      ),
    );
  }
}

class _CheckTile extends StatelessWidget {
  const _CheckTile({required this.check, required this.label, required this.onRerun});

  final DiagCheck check;
  final String label;
  final VoidCallback onRerun;

  @override
  Widget build(BuildContext context) {
    final color = switch (check.status) {
      CheckStatus.pass => Colors.green,
      CheckStatus.warn => Colors.orange,
      CheckStatus.fail => Theme.of(context).colorScheme.error,
      CheckStatus.unknown => Colors.blueGrey,
    };
    final icon = switch (check.status) {
      CheckStatus.pass => Icons.check_circle,
      CheckStatus.warn => Icons.warning_amber,
      CheckStatus.fail => Icons.cancel,
      CheckStatus.unknown => Icons.help_outline,
    };
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      child: ExpansionTile(
        leading: Icon(icon, color: color),
        title: Text(label),
        subtitle: Text(
          check.detail,
          maxLines: 2,
          overflow: TextOverflow.ellipsis,
        ),
        trailing: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(
              check.status.name.toUpperCase(),
              style: Theme.of(context)
                  .textTheme
                  .labelSmall
                  ?.copyWith(color: color, fontWeight: FontWeight.w700),
            ),
            IconButton(
              tooltip: 'Re-run this check',
              onPressed: onRerun,
              icon: const Icon(Icons.refresh, size: 18),
            ),
          ],
        ),
        children: [
          if (check.data.isEmpty)
            const Padding(
              padding: EdgeInsets.all(16),
              child: Text('No additional data.'),
            )
          else
            Container(
              width: double.infinity,
              padding: const EdgeInsets.all(16),
              child: SelectableText(
                const JsonEncoder.withIndent('  ').convert(check.data),
                style: Theme.of(context)
                    .textTheme
                    .bodySmall
                    ?.copyWith(fontFamily: 'monospace'),
              ),
            ),
        ],
      ),
    );
  }
}
