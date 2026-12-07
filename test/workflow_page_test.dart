import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';

import 'package:ai_clipper/engine/protocol.dart';
import 'package:ai_clipper/models/workflow_models.dart';
import 'package:ai_clipper/state/app_state.dart';
import 'package:ai_clipper/ui/pages/workflows_page.dart';

import 'fakes.dart';

Map<String, dynamic> workflowJson({
  String id = 'wf-1',
  String status = 'WAITING_FOR_APPROVAL',
  String? currentStage = 'review',
  String? errorCode,
  String? errorMessage,
  int finished = 5,
}) {
  Map<String, dynamic> stage(String id, String name, String status,
          {String message = '', int attempts = 0}) =>
      {
        'id': id,
        'name': name,
        'status': status,
        'required': true,
        'enabled': true,
        'dependencies': const <String>[],
        'result': const <String, dynamic>{},
        'error': status == 'FAILED'
            ? {
                'code': errorCode ?? 'STAGE_ERROR',
                'message': errorMessage ?? 'Stage failed',
                'retry_safe': true,
                'requires_user_action': 'Retry the stage.',
              }
            : null,
        'message': message,
        'attempts': attempts,
      };
  return {
    'id': id,
    'project_id': 'p1',
    'name': 'Launch workflow',
    'template_id': 'tpl-full-pipeline',
    'template_name': 'Research → publish',
    'status': status,
    'current_stage': currentStage,
    'config': const <String, dynamic>{},
    'stages': [
      stage('research', 'Content Research', 'SUCCEEDED'),
      stage('ranking', 'Ranking Studio', 'SUCCEEDED'),
      stage('production', 'Production Planning', 'SUCCEEDED'),
      stage('render', 'Video Rendering', 'SUCCEEDED'),
      stage('qc', 'Quality Control', 'SUCCEEDED'),
      stage('review', 'Review & Approval',
          status == 'FAILED' ? 'FAILED' : status),
      stage('publish', 'YouTube Publishing', 'PENDING'),
      stage('analytics', 'Creator Analytics', 'PENDING'),
    ],
    'error': status == 'FAILED' || errorCode != null
        ? {
            'code': errorCode ?? 'REVIEW_REJECTED',
            'stage': 'review',
            'message': errorMessage ?? 'Canonical review rejected.',
            'retry_safe': true,
            'requires_user_action': 'Revise and resubmit.',
          }
        : null,
    'created_at': '2026-11-10T00:00:00Z',
    'updated_at': '2026-11-10T00:05:00Z',
    'started_at': '2026-11-10T00:00:10Z',
    'finished_at': null,
    'progress': {
      'total_stages': 8,
      'finished_stages': finished,
      'percent': finished / 8 * 100,
      'current_stage': currentStage,
    },
  };
}

Future<AppState> pumpWorkflows(
  WidgetTester tester,
  FakeGateway gateway,
) async {
  tester.view.physicalSize = const Size(1400, 1400);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(() {
    tester.view.resetPhysicalSize();
    tester.view.resetDevicePixelRatio();
  });
  final state = AppState(gateway: gateway);
  await tester.pumpWidget(
    ChangeNotifierProvider<AppState>.value(
      value: state,
      child: const MaterialApp(home: WorkflowsPage()),
    ),
  );
  await tester.pumpAndSettle();
  addTearDown(() async {
    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
    state.dispose();
  });
  return state;
}

void main() {
  group('workflow models', () {
    test('parses persisted status, stages and progress without inventing data',
        () {
      final record = WorkflowRecord.fromJson(workflowJson(finished: 3));
      expect(record.status, 'WAITING_FOR_APPROVAL');
      expect(record.needsApproval, isTrue);
      expect(record.canResume, isTrue);
      expect(record.canStart, isFalse);
      expect(record.progressPercent, closeTo(37.5, 0.01));
      expect(record.stageSummary, '3 of 8 stages');
      expect(record.currentStageRecord?.id, 'review');
      expect(record.stage('publish')?.status, 'PENDING');
      expect(record.stage('research')?.isFinished, isTrue);
      expect(record.errorMessage, isEmpty);
    });

    test('tolerates malformed stage and exposes failure details', () {
      final json = workflowJson(
        status: 'FAILED',
        currentStage: 'review',
        errorCode: 'REVIEW_REJECTED',
        errorMessage: 'Needs a better hook.',
      );
      final stages = (json['stages'] as List).cast<dynamic>().toList()
        ..add('not-a-stage');
      json['stages'] = stages;
      final record = WorkflowRecord.fromJson(json);
      final review = record.stage('review')!;
      expect(review.hasFailed, isTrue);
      expect(review.errorMessage, 'Needs a better hook.');
      expect(record.error?['code'], 'REVIEW_REJECTED');
      expect(record.canRetry, isTrue);
      expect(record.canResume, isFalse);
      expect(record.canDelete, isTrue);
    });

    test('summary counts are read from the engine, not derived by the UI', () {
      final summary = WorkflowSummary.fromJson({
        'counts': {'RUNNING': 2, 'FAILED': 1},
        'total': 3,
        'active': 2,
        'awaiting_approval': 0,
        'queued': 0,
        'failed': 1,
        'completed': 0,
        'recent': [workflowJson(status: 'RUNNING')],
      });
      expect(summary.total, 3);
      expect(summary.counts['RUNNING'], 2);
      expect(summary.recent.single.status, 'RUNNING');
    });
  });

  group('workflow state', () {
    test('workflow.update replaces the record and keeps artifacts', () async {
      final gateway = FakeGateway();
      final state = AppState(gateway: gateway);
      addTearDown(state.dispose);
      gateway.emitEvent('workflow.update', {
        'project_id': 'p1',
        'workflow': workflowJson(),
      });
      await Future<void>.delayed(Duration.zero);
      expect(state.workflows, hasLength(1));
      expect(state.workflows.single.status, 'WAITING_FOR_APPROVAL');

      gateway.emitEvent('workflow.update', {
        'project_id': 'p1',
        'workflow': workflowJson(status: 'COMPLETED', currentStage: null),
      });
      await Future<void>.delayed(Duration.zero);
      expect(state.workflows, hasLength(1));
      expect(state.workflows.single.status, 'COMPLETED');
    });

    test('a failed action surfaces the engine error and keeps the list',
        () async {
      final gateway = FakeGateway();
      gateway.responses['workflow.list'] = {
        'workflows': [workflowJson(status: 'RUNNING', currentStage: 'render')],
      };
      gateway.responses['workflow.summary'] = {'total': 1, 'active': 1};
      gateway.responses['workflow.get'] = {
        'workflow': workflowJson(status: 'RUNNING', currentStage: 'render'),
      };
      gateway.errors['workflow.pause'] =
          const RpcError('ENGINE_ERROR', 'Render worker unavailable');
      final state = AppState(gateway: gateway);
      addTearDown(state.dispose);
      await state.refreshWorkflows();
      final ok = await state.pauseWorkflow('p1', 'wf-1');
      expect(ok, isFalse);
      expect(state.lastError, contains('Render worker unavailable'));
      expect(state.workflows, hasLength(1));
    });
  });

  group('workflow page', () {
    Map<String, Map<String, dynamic>> responses() => {
          'projects.list': {
            'projects': [
              {
                'id': 'p1',
                'name': 'Launch project',
                'status': 'ready',
                'created_at': '2026-11-10T00:00:00Z',
                'updated_at': '2026-11-10T00:00:00Z',
              },
            ],
          },
          'workflow.templates.list': {
            'templates': [
              {
                'id': 'tpl-full-pipeline',
                'name': 'Research → publish',
                'description': 'Full pipeline',
                'builtin': true,
                'config': const <String, dynamic>{},
                'updated_at': '2026-11-10T00:00:00Z',
              },
            ],
          },
          'workflow.list': {
            'workflows': [
              workflowJson(),
              workflowJson(
                id: 'wf-2',
                status: 'FAILED',
                currentStage: 'review',
                errorCode: 'REVIEW_REJECTED',
                errorMessage: 'Needs a better hook.',
                finished: 4,
              ),
            ],
          },
          'workflow.summary': {
            'counts': {'WAITING_FOR_APPROVAL': 1, 'FAILED': 1},
            'total': 2,
            'active': 1,
            'awaiting_approval': 1,
            'queued': 0,
            'failed': 1,
            'completed': 0,
            'recent': const <dynamic>[],
          },
          'workflow.get': {
            'workflow': workflowJson(),
            'artifacts': {
              'research': {'result_count': 2},
              'render': {'render_id': 'r-1'},
            },
          },
        };

    testWidgets('shows persisted overview, stages and approval control',
        (tester) async {
      final gateway = FakeGateway()..responses.addAll(responses());
      await pumpWorkflows(tester, gateway);

      expect(find.text('Workflow Automation'), findsOneWidget);
      expect(find.text('Awaiting approval 1'), findsOneWidget);
      expect(find.text('Failed 1'), findsOneWidget);
      expect(find.text('Launch workflow'), findsWidgets);
      expect(find.text('Resume & check approval'), findsOneWidget);
      expect(find.text('Review & Approval'), findsWidgets);
      expect(find.textContaining('5 of 8 stages'), findsWidgets);
      expect(find.textContaining('Progress counts completed stages only'),
          findsOneWidget);

      await tester.tap(find.text('Resume & check approval'));
      await tester.pumpAndSettle();
      expect(gateway.methodsCalled, contains('workflow.resume'));
      final index = gateway.methodsCalled.indexOf('workflow.resume');
      expect(gateway.paramsByCall[index], {
        'project_id': 'p1',
        'workflow_id': 'wf-1',
      });
    });

    testWidgets('failed workflow shows actionable error and retry', (tester) async {
      final gateway = FakeGateway()..responses.addAll(responses());
      final failed = workflowJson(
        id: 'wf-2',
        status: 'FAILED',
        currentStage: 'review',
        errorCode: 'REVIEW_REJECTED',
        errorMessage: 'Needs a better hook.',
        finished: 4,
      );
      failed['name'] = 'Rejected workflow';
      final listed = (gateway.responses['workflow.list']!['workflows'] as List);
      (listed[1] as Map)['name'] = 'Rejected workflow';
      gateway.responses['workflow.get'] = {'workflow': failed};
      await pumpWorkflows(tester, gateway);
      await tester.tap(find.text('Rejected workflow').first);
      await tester.pumpAndSettle();

      expect(find.text('REVIEW_REJECTED · review'), findsOneWidget);
      expect(find.text('Needs a better hook.'), findsWidgets);
      expect(find.text('Retry'), findsOneWidget);
      expect(find.text('Retry safe: yes · previous artifacts preserved'),
          findsOneWidget);
    });
  });
}
