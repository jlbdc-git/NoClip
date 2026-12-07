import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';

import 'package:ai_clipper/models/autonomy_models.dart';
import 'package:ai_clipper/state/app_state.dart';
import 'package:ai_clipper/ui/pages/autonomy_page.dart';

import 'fakes.dart';

Map<String, dynamic> autonomyDashboardJson({
  String planStatus = 'WAITING_FOR_APPROVAL',
  bool learningAvailable = false,
}) =>
    {
      'goals': {
        'niche': 'Evidence-led explainers',
        'audience': 'curious viewers',
        'language': 'en',
        'formats': ['top5'],
        'preferred_duration_s': 60,
        'publishing_frequency': 'weekly',
        'platforms': ['youtube'],
        'tone': 'informative',
        'prioritize': ['evidence'],
        'avoid': ['gossip'],
        'quality_requirements': 'Cite saved sources',
        'autonomy_level': 3,
        'publish_after_approval': false,
        'research_requirements': {'min_sources': 2},
        'resources': {'allow_rendering': true, 'max_concurrent_jobs': 1},
        'policy': {
          'max_retries': 1,
          'daily_research_limit': 3,
          'daily_production_limit': 2,
          'max_concurrent_jobs': 1,
          'auto_retry_safe': true,
          'publishing_authorization': 'canonical',
        },
      },
      'level': {
        'value': 3,
        'name': 'Conditional autonomy',
        'description': 'Runs within limits and stops at approval.',
        'auto_research': true,
        'auto_start': true,
        'auto_retry': true,
      },
      'levels': [
        {
          'value': 1,
          'name': 'Assisted',
          'description': 'Recommendations only.',
          'auto_research': false,
          'auto_start': false,
          'auto_retry': false,
        },
        {
          'value': 3,
          'name': 'Conditional autonomy',
          'description': 'Runs within limits and stops at approval.',
          'auto_research': true,
          'auto_start': true,
          'auto_retry': true,
        },
      ],
      'plans': [
        {
          'id': 'ap-1',
          'project_id': 'p1',
          'name': 'Autonomous plan: evidence',
          'query': 'evidence explainers',
          'status': planStatus,
          'autonomy_level': 3,
          'autonomy_name': 'Conditional autonomy',
          'error': null,
          'monitor': {
            'workflow_id': 'wf-1',
            'status': 'WAITING_FOR_APPROVAL',
            'current_stage': 'review',
            'progress': {'percent': 75.0, 'finished_stages': 6},
            'error': null,
            'render_id': 'r-1',
            'review_status': 'pending',
          },
          'opportunities': [
            {
              'id': 'opp-1',
              'name': 'Evidence topic',
              'description': 'A provider result',
              'url': 'https://example.com/a',
              'score': 7.4,
              'confidence': 0.8,
              'eligible': true,
              'reason': 'Goal relevance 8/10; evidence 6/10.',
              'source_ids': ['s-1'],
              'evidence_ids': ['e-1'],
              'components': {
                'Goal relevance': {
                  'value': 8.0,
                  'basis': 'Two goal keywords occur.',
                  'observed': true,
                  'confidence': 0.7,
                },
              },
            },
          ],
          'ranking_id': 'rk-1',
          'workflow_id': 'wf-1',
          'retry_count': 0,
          'corrections': [],
          'decisions': [],
          'created_at': '2026-11-11T00:00:00Z',
          'updated_at': '2026-11-11T00:01:00Z',
        },
      ],
      'summary': {
        'PROPOSED': 0,
        'RUNNING': 0,
        'WAITING_FOR_APPROVAL': 1,
        'FAILED': 0,
        'COMPLETED': 0,
        'total': 1,
      },
      'opportunities': [
        {
          'id': 'opp-1',
          'name': 'Evidence topic',
          'description': 'A provider result',
          'url': 'https://example.com/a',
          'score': 7.4,
          'confidence': 0.8,
          'eligible': true,
          'reason': 'Goal relevance 8/10; evidence 6/10.',
          'source_ids': ['s-1'],
          'evidence_ids': ['e-1'],
          'components': {
            'Goal relevance': {
              'value': 8.0,
              'basis': 'Two goal keywords occur.',
              'observed': true,
              'confidence': 0.7,
            },
          },
        },
      ],
      'approvals': planStatus == 'WAITING_FOR_APPROVAL'
          ? [
              {
                'plan_id': 'ap-1',
                'project_id': 'p1',
                'name': 'Autonomous plan: evidence',
                'workflow_id': 'wf-1',
                'render_id': 'r-1',
                'review_status': 'pending',
                'stage': 'review',
              },
            ]
          : [],
      'learning': {
        'available': learningAvailable,
        'confidence': 'low',
        'reason': 'Connect YouTube Analytics to use real performance.',
        'topics': learningAvailable
            ? [
                {'label': 'Evidence', 'views': 120, 'videos': 2},
              ]
            : [],
        'categories': [],
        'insights': [],
        'recommendations': [
          'Connect YouTube Analytics before drawing performance conclusions.',
        ],
      },
      'activity': [
        {
          'id': 'act-1',
          'type': 'content_awaiting_approval',
          'message': 'Waiting for canonical content approval',
          'at': '2026-11-11T00:01:00Z',
        },
      ],
      'limits': {
        'daily_research_limit': 3,
        'daily_production_limit': 2,
        'active_plans': 0,
      },
      'analytics': {'configured': false, 'connected': false},
    };

Future<AppState> pumpAutonomy(
  WidgetTester tester,
  FakeGateway gateway,
) async {
  tester.view.physicalSize = const Size(1500, 1400);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(() {
    tester.view.resetPhysicalSize();
    tester.view.resetDevicePixelRatio();
  });
  final state = AppState(gateway: gateway);
  await tester.pumpWidget(
    ChangeNotifierProvider<AppState>.value(
      value: state,
      child: const MaterialApp(home: AutonomyPage()),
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
  group('autonomy models', () {
    test('parses persisted goals, plans, confidence and unavailable learning',
        () {
      final dashboard =
          AutonomyDashboard.fromJson(autonomyDashboardJson());
      expect(dashboard.goals.niche, 'Evidence-led explainers');
      expect(dashboard.level.value, 3);
      expect(dashboard.plans.single.needsContentApproval, isTrue);
      expect(dashboard.plans.single.progressPercent, 75);
      expect(dashboard.opportunities.single.score, 7.4);
      expect(dashboard.learningAvailable, isFalse);
      expect(dashboard.approvals.single.reviewStatus, 'pending');
      expect(dashboard.total, 1);
    });

    test('missing fields stay unavailable rather than inventing data', () {
      final plan = AutonomyPlan.fromJson(const {});
      expect(plan.status, 'PROPOSED');
      expect(plan.progressPercent, 0);
      expect(plan.opportunities, isEmpty);
      expect(plan.monitor, isEmpty);
    });
  });

  group('autonomous creator page', () {
    testWidgets('renders persisted goal, opportunity and approval state',
        (tester) async {
      final gateway = FakeGateway();
      gateway.responses['projects.list'] = {
        'projects': [
          {'id': 'p1', 'name': 'Autonomy project', 'status': 'active'},
        ],
      };
      gateway.responses['autonomy.dashboard'] = autonomyDashboardJson();
      await pumpAutonomy(tester, gateway);
      await tester.drag(find.byType(ListView), const Offset(0, -700));
      await tester.pumpAndSettle();
      expect(find.text('Autonomous Creator'), findsOneWidget);
      expect(find.textContaining('Evidence-led explainers', findRichText: true),
          findsOneWidget);
      expect(find.text('Opportunity center'), findsOneWidget);
      expect(find.text('Autonomous plan: evidence'), findsWidgets);
      expect(find.text('Approve content'), findsOneWidget);
      expect(find.text('Reject'), findsWidgets);
      expect(find.textContaining('Connect YouTube Analytics'), findsWidgets);
    });

    testWidgets('approval center records the canonical decision',
        (tester) async {
      final gateway = FakeGateway();
      gateway.responses['projects.list'] = {
        'projects': [
          {'id': 'p1', 'name': 'Autonomy project', 'status': 'active'},
        ],
      };
      gateway.responses['autonomy.dashboard'] = autonomyDashboardJson();
      gateway.responses['autonomy.plan.review'] = {'plan': {}};
      await pumpAutonomy(tester, gateway);
      await tester.tap(find.text('Approve content'));
      await tester.pumpAndSettle();
      expect(gateway.methodsCalled, contains('autonomy.plan.review'));
      final call = gateway.paramsByCall[
          gateway.methodsCalled.indexOf('autonomy.plan.review')];
      expect(call?['plan_id'], 'ap-1');
      expect(call?['decision'], 'approved');
      expect(call?['reviewer'], 'user');
    });

    testWidgets('plan approval uses the plan approval RPC', (tester) async {
      final gateway = FakeGateway();
      gateway.responses['projects.list'] = {
        'projects': [
          {'id': 'p1', 'name': 'Autonomy project', 'status': 'active'},
        ],
      };
      gateway.responses['autonomy.dashboard'] = autonomyDashboardJson(
        planStatus: 'AWAITING_PLAN_APPROVAL',
      );
      gateway.responses['autonomy.plan.approve'] = {'plan': {}};
      await pumpAutonomy(tester, gateway);
      await tester.tap(find.text('Approve plan'));
      await tester.pumpAndSettle();
      expect(gateway.methodsCalled, contains('autonomy.plan.approve'));
    });

    testWidgets('editing goals saves the configured autonomy policy',
        (tester) async {
      final gateway = FakeGateway();
      gateway.responses['projects.list'] = {
        'projects': [
          {'id': 'p1', 'name': 'Autonomy project', 'status': 'active'},
        ],
      };
      gateway.responses['autonomy.dashboard'] = autonomyDashboardJson();
      gateway.responses['autonomy.goals.save'] = {'goals': {}};
      await pumpAutonomy(tester, gateway);
      await tester.tap(find.text('Edit goals').first);
      await tester.pumpAndSettle();
      expect(find.text('Creator goals'), findsOneWidget);
      await tester.tap(find.text('Save goals'));
      await tester.pumpAndSettle();
      expect(gateway.methodsCalled, contains('autonomy.goals.save'));
      final call = gateway.paramsByCall[
          gateway.methodsCalled.indexOf('autonomy.goals.save')];
      expect((call?['goals'] as Map?)?['autonomy_level'], 3);
    });
  });
}
