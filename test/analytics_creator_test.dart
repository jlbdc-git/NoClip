import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';

import 'package:ai_clipper/models/analytics_models.dart';
import 'package:ai_clipper/state/app_state.dart';
import 'package:ai_clipper/ui/pages/analytics_page.dart';

import 'fakes.dart';

Map<String, dynamic> _emptyAnalytics() => {
  'analytics': {
    'generated_at': '2026-11-10T09:00:00Z',
    'processing': <String, dynamic>{},
    'queue': <String, dynamic>{},
    'publishing': <String, dynamic>{},
    'campaigns': <String, dynamic>{},
    'storage': <String, dynamic>{},
  },
};

Map<String, dynamic> _fullAnalytics() => {
  'analytics': {
    'generated_at': '2026-11-10T09:00:00Z',
    'processing': {
      'projects': 1,
      'sources_imported': 1,
      'transcripts_ready': 0,
      'clip_documents': 2,
      'renders_completed': 1,
      'renders_failed': 0,
      'review_approved': 1,
      'review_other': 0,
    },
    'queue': <String, dynamic>{},
    'publishing': {'published_total': 2, 'publish_failed': 0},
    'campaigns': {'profiles': 0, 'attached_projects': 0},
    'storage': {'data_root': 'C:/workspace', 'per_dir': <dynamic>[]},
  },
};

Map<String, dynamic> _dashboardJson() => {
  'channel': {
    'id': 'UC-test',
    'title': 'Test Channel',
    'thumbnail': '',
    'public_views': 12000,
    'public_subscribers': 321,
    'public_videos': 7,
  },
  'period': {
    'days': 28,
    'start': '2026-10-14',
    'end': '2026-11-10',
    'previous_start': '2026-09-16',
    'previous_end': '2026-10-13',
    'label': 'Last 28 days',
  },
  'overview': {
    'channel_total': {
      'views': 4200,
      'likes': 210,
      'comments': 42,
      'shares': 8,
      'estimatedMinutesWatched': 550,
      'averageViewDuration': 64.5,
      'averageViewPercentage': 48.2,
      'subscribersGained': 12,
      'subscribersLost': 3,
    },
    'availability': {
      'views': 'available',
      'estimatedMinutesWatched': 'available',
    },
    'previous': {'views': 3000, 'likes': 150},
    'change': {
      'views': {'value': 1200, 'pct': 40.0, 'reason': null},
      'likes': {'value': 60, 'pct': 40.0, 'reason': null},
    },
    'published_videos': 2,
    'observed_days': 28,
    'lifetime_public': {'views': 12000, 'subscribers': 321, 'videos': 7},
    'source': 'YouTube Analytics API (period) + Data API (lifetime)',
  },
  'videos': [
    {
      'video_id': 'v1',
      'title': 'The Better Omelette',
      'thumbnail': '',
      'published_at': '2026-10-01T10:00:00Z',
      'privacy_status': 'public',
      'video_availability': 'available',
      'project_id': 'p1',
      'project_name': 'Kitchen Takes',
      'topic': 'Breakfast',
      'metrics': {
        'views': 3200,
        'likes': 180,
        'comments': 32,
        'shares': 6,
        'estimatedMinutesWatched': 430,
        'averageViewDuration': 71.0,
      },
      'availability': {'views': 'available'},
      'engagement_rate': 6.81,
      'previous_views': 2400,
      'growth': {'value': 800, 'pct': 33.3, 'reason': null},
      'observed_days': 28,
    },
    {
      'video_id': 'v2',
      'title': 'Second Video',
      'thumbnail': '',
      'published_at': '2026-10-10T10:00:00Z',
      'video_availability': 'available',
      'project_name': 'Kitchen Takes',
      'metrics': {'views': 1000, 'likes': 30, 'comments': 10},
      'engagement_rate': 4.0,
      'previous_views': 600,
      'growth': {'value': 400, 'pct': 66.7, 'reason': null},
    },
  ],
  'projects': [
    {
      'label': 'Kitchen Takes',
      'videos': 2,
      'views': 4200,
      'likes': 210,
      'comments': 42,
      'shares': 8,
      'watch_minutes': 550,
      'engagement_rate': 6.19,
      'projects': ['p1'],
      'video_ids': ['v1', 'v2'],
    },
  ],
  'topics': [
    {
      'label': 'Breakfast',
      'videos': 1,
      'views': 3200,
      'likes': 180,
      'comments': 32,
      'shares': 6,
      'watch_minutes': 430,
      'engagement_rate': 6.81,
      'projects': ['p1'],
      'video_ids': ['v1'],
    },
  ],
  'periods': [
    {
      'label': '2026-10',
      'videos': 2,
      'views': 4200,
      'likes': 210,
      'comments': 42,
      'shares': 8,
      'watch_minutes': 550,
      'engagement_rate': 6.19,
      'projects': ['p1'],
      'video_ids': ['v1', 'v2'],
    },
  ],
  'trends': [
    {'date': '2026-11-01', 'views': 100, 'likes': 4},
    {'date': '2026-11-02', 'views': 150, 'likes': 8},
    {'date': '2026-11-03', 'views': 130, 'likes': 6},
  ],
  'insights': [
    {
      'id': 'top-views',
      'title': 'Most viewed: The Better Omelette',
      'detail': '3,200 views in the selected period.',
      'period': '2026-10-14 to 2026-11-10',
      'calculation': 'Largest sum of views for one video in the period.',
      'evidence': {
        'video_ids': ['v1'],
        'project_ids': ['p1'],
      },
      'confidence': 'high',
    },
  ],
  'retention': null,
  'sync': {'state': 'success', 'last_success_at': '2026-11-10T09:00:00Z'},
  'empty': false,
  'generated_at': '2026-11-10T09:01:00Z',
};

void main() {
  testWidgets('creator dashboard renders real metrics, insights and sorting', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(1400, 3200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final gateway = FakeGateway();
    gateway.responses['analytics.get'] = _fullAnalytics();
    gateway.responses['analytics.sync.status'] = {
      'configured': true,
      'connected': true,
      'channel': {'id': 'UC-test', 'title': 'Test Channel'},
      'sync': {'state': 'success', 'last_success_at': '2026-11-10T09:00:00Z'},
    };
    gateway.responses['analytics.dashboard'] = {'dashboard': _dashboardJson()};
    final state = AppState(gateway: gateway);

    await tester.pumpWidget(
      ChangeNotifierProvider<AppState>.value(
        value: state,
        child: const MaterialApp(home: AnalyticsPage()),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('Creator performance'), findsOneWidget);
    expect(find.text('The Better Omelette'), findsOneWidget);
    expect(find.text('Most viewed: The Better Omelette'), findsOneWidget);
    expect(find.text('Evidence-based insights'), findsOneWidget);
    expect(find.text('4,200'), findsWidgets);
    expect(find.text('+40.0% vs previous'), findsWidgets);
    expect(find.text('Views trend'), findsOneWidget);
    expect(find.text('Compare performance'), findsOneWidget);
    expect(find.text('YouTube connected'), findsOneWidget);

    await tester.tap(find.byType(DropdownButton<String>).first);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Best engagement').last);
    await tester.pumpAndSettle();
    expect(find.text('The Better Omelette'), findsOneWidget);
  });

  testWidgets('permission-required state is honest and does not invent data', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['analytics.get'] = _emptyAnalytics();
    gateway.responses['analytics.sync.status'] = {
      'configured': true,
      'connected': false,
      'sync': {
        'state': 'auth_required',
        'last_error': {
          'code': 'ANALYTICS_AUTH_REQUIRED',
          'message': 'YouTube authorization expired or was revoked; reconnect.',
        },
      },
    };
    final state = AppState(gateway: gateway);

    await tester.pumpWidget(
      ChangeNotifierProvider<AppState>.value(
        value: state,
        child: const MaterialApp(home: AnalyticsPage()),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('Permission required'), findsOneWidget);
    expect(find.text('Connect a channel to collect analytics'), findsOneWidget);
    expect(find.textContaining('reconnect'), findsWidgets);
    expect(state.creatorDashboard, isNull);
  });

  testWidgets('sync button reports an already-running sync', (tester) async {
    final gateway = FakeGateway();
    gateway.responses['analytics.get'] = _emptyAnalytics();
    gateway.responses['analytics.sync.status'] = {
      'configured': true,
      'connected': true,
    };
    gateway.responses['analytics.sync.start'] = {
      'started': false,
      'reason': 'already_running',
    };
    final state = AppState(gateway: gateway);
    await tester.pumpWidget(
      ChangeNotifierProvider<AppState>.value(
        value: state,
        child: const MaterialApp(home: AnalyticsPage()),
      ),
    );
    await tester.pumpAndSettle();

    await tester.tap(find.byTooltip('Sync YouTube analytics'));
    await tester.pumpAndSettle();
    expect(
      find.text('Analytics synchronization is already running.'),
      findsOneWidget,
    );
  });

  test('dashboard parser keeps absent metrics unavailable', () {
    final dashboard = CreatorDashboard.fromJson(_dashboardJson());
    expect(dashboard.overview.channelTotal['views'], 4200);
    expect(dashboard.overview.channelTotal['estimatedRevenue'], isNull);
    expect(dashboard.videos.first.growth.pct, 33.3);
    expect(dashboard.insights.first.calculation, contains('Largest sum'));
    final empty = CreatorDashboard.fromJson({
      'period': <String, dynamic>{},
      'overview': <String, dynamic>{},
      'sync': <String, dynamic>{},
      'empty': true,
    });
    expect(empty.overview.channelTotal['views'], isNull);
    expect(empty.videos, isEmpty);
  });
}
