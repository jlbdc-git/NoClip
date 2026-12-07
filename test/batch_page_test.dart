import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';

import 'package:ai_clipper/state/app_state.dart';
import 'package:ai_clipper/ui/pages/batch_page.dart';

import 'fakes.dart';

/// Phase 6 - the batch processing page.
///
/// The page must only ever show numbers the engine measured: throughput comes
/// from real work time, and an unmeasured queue says so instead of guessing.
FakeGateway queueGateway({
  List<Map<String, dynamic>>? jobs,
  bool queuePaused = false,
  Map<String, dynamic>? stats,
  List<Map<String, dynamic>> projects = const [],
}) {
  final gateway = FakeGateway();
  gateway.responses.addAll({
    'projects.list': {'projects': projects},
    'queue.list': fakeQueueOverviewJson(jobs: jobs, queuePaused: queuePaused,
        stats: stats),
    'queue.stats': {
      'stats': stats ?? fakeQueueStatsJson(),
      'system': fakeSystemInfoJson(),
      'queue_paused': queuePaused,
      'running_id': null,
      'db_path': r'C:\fake\workspace\queue\queue.db',
    },
  });
  return gateway;
}

Map<String, dynamic> projectWithMedia() => {
      'id': 'p1',
      'name': 'Interview Source',
      'status': 'ready',
      'notes': '',
      'created_at': '2026-10-05T00:00:00Z',
      'updated_at': '2026-10-05T00:00:00Z',
      'source_media': {
        'path': r'C:\fake\sources\source.mp4',
        'filename': 'source.mp4',
        'duration_s': 24.0,
        'size_bytes': 1200000,
      },
      'transcript': {'status': 'ready', 'segment_count': 4},
      'clips': null,
      'renders': {'status': 'ready'},
    };

Map<String, dynamic> clipsDocument() => {
      'project_id': 'p1',
      'scorer': 'heuristic',
      'candidates': [
        {
          'id': 'c001',
          'start': 2.0,
          'end': 10.0,
          'duration_s': 8.0,
          'score': 91.0,
          'components': {'hook': 88.0},
          'reason': 'Strong hook',
          'kept': true,
          'selected': true,
          'overridden': false,
          'text_preview': 'Today we measure one thing that actually matters.',
          'segment_ids': [0],
        },
        {
          'id': 'c002',
          'start': 12.0,
          'end': 18.0,
          'duration_s': 6.0,
          'score': 74.0,
          'components': {'hook': 60.0},
          'reason': 'Solid middle',
          'kept': true,
          'selected': true,
          'overridden': false,
          'text_preview': 'Second candidate clip.',
          'segment_ids': [1],
        },
      ],
      'stats': {'kept': 2, 'filtered_out': 0, 'elapsed_s': 0.4},
      'disclaimer': 'Internal ranking - not a virality guarantee',
      'generated_at': '2026-10-05T00:00:00Z',
      'llm': null,
    };

Future<AppState> pumpBatch(
  WidgetTester tester,
  FakeGateway gateway, {
  Map<String, Map<String, dynamic>>? extra,
}) async {
  if (extra != null) gateway.responses.addAll(extra);
  // The page is a long scrolling document: a tall surface lets the
  // assertions see it without scrolling gymnastics.
  tester.view.physicalSize = const Size(1500, 3000);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(() {
    tester.view.resetPhysicalSize();
    tester.view.resetDevicePixelRatio();
  });
  final state = AppState(gateway: gateway);
  await tester.pumpWidget(
    ChangeNotifierProvider<AppState>.value(
      value: state,
      child: const MaterialApp(home: BatchPage()),
    ),
  );
  await tester.pumpAndSettle();
  addTearDown(() async {
    // Unmount so the page's resource-polling timer is cancelled.
    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
  });
  return state;
}

void main() {
  testWidgets('shows measured throughput and a live machine panel',
      (tester) async {
    final gateway = queueGateway(
      jobs: [
        fakeQueueJobJson(
          id: 'q-done',
          status: 'completed',
          message: 'Done: r-1 (1080x1920, 8.0s)',
          attempts: 1,
          workS: 4.0,
          mediaS: 24.0,
          speedX: 6.0,
          finishedAt: '2026-10-05T12:00:30Z',
        ),
        fakeQueueJobJson(id: 'q-next', priority: 1, message: 'Queued'),
      ],
      stats: fakeQueueStatsJson(completed: 1, failed: 0, queued: 1),
    );
    await pumpBatch(tester, gateway);

    expect(find.text('Batch processing'), findsOneWidget);
    expect(find.text('Throughput (measured)'), findsOneWidget);
    expect(find.text('3.47\u00d7 realtime'), findsOneWidget);
    expect(find.textContaining('120.0s of source video'), findsOneWidget);
    expect(find.text('Machine'), findsOneWidget);
    expect(find.textContaining('of 16 logical cores'), findsOneWidget);
    expect(find.textContaining('VRAM'), findsOneWidget);
    expect(find.textContaining('queue.db'), findsOneWidget);
    // Only the finished job has a measured speed.
    expect(find.textContaining('6.00\u00d7 realtime'), findsOneWidget);
    expect(find.text('done 1'), findsOneWidget);
    expect(find.text('queued 1'), findsOneWidget);
  });

  testWidgets('refuses to invent a speed or ETA before measuring',
      (tester) async {
    final gateway = queueGateway(
      jobs: [fakeQueueJobJson(id: 'q-1', status: 'running', progress: 60.0)],
      stats: fakeQueueStatsJson(
          speedX: null, completed: 0, failed: 0, queued: 0, running: 1),
    );
    await pumpBatch(tester, gateway);

    expect(find.text('not measured yet'), findsOneWidget);
    expect(
      find.textContaining('Throughput appears once a job has processed real media'),
      findsOneWidget,
    );
    expect(find.textContaining('realtime'), findsNothing);
  });

  testWidgets('shows a failed job with its real error code and one action',
      (tester) async {
    final gateway = queueGateway(jobs: [
      fakeQueueJobJson(
        id: 'q-bad',
        status: 'failed',
        message: 'Unknown clip ghost-clip',
        error: 'Unknown clip ghost-clip',
        errorCode: 'NOT_FOUND',
        attempts: 1,
        finishedAt: '2026-10-05T12:00:20Z',
      ),
    ]);
    await pumpBatch(tester, gateway);

    expect(
      find.textContaining('NOT_FOUND: Unknown clip ghost-clip'),
      findsOneWidget,
    );
    expect(find.text('failed 1'), findsOneWidget);
    expect(find.byTooltip('Retry'), findsOneWidget);
    expect(find.byTooltip('Pause'), findsNothing);
    expect(find.byTooltip('Cancel'), findsNothing);
  });

  testWidgets('job actions call the matching queue method', (tester) async {
    final gateway = queueGateway(jobs: [
      fakeQueueJobJson(id: 'q-a', priority: 0, message: 'Queued'),
      fakeQueueJobJson(id: 'q-b', priority: 1, message: 'Queued'),
      fakeQueueJobJson(id: 'q-c', priority: 2, message: 'Queued'),
    ]);
    await pumpBatch(tester, gateway);

    // The first pending job cannot move earlier.
    final moveUp = tester.widget<IconButton>(find.ancestor(
      of: find.byTooltip('Run earlier').first,
      matching: find.byType(IconButton),
    ));
    expect(moveUp.onPressed, isNull);

    await tester.tap(find.byTooltip('Run later').first);
    await tester.pumpAndSettle();
    final reorderIndex = gateway.methodsCalled.indexOf('queue.reorder');
    expect(reorderIndex, isNonNegative);
    expect(gateway.paramsByCall[reorderIndex], {'id': 'q-a', 'position': 1});

    await tester.tap(find.byTooltip('Pause').first);
    await tester.pumpAndSettle();
    expect(gateway.methodsCalled, contains('queue.pause'));

    await tester.tap(find.byTooltip('Cancel').first);
    await tester.pumpAndSettle();
    expect(gateway.methodsCalled, contains('queue.cancel'));
  });

  testWidgets('the app bar toggles the queue-wide pause', (tester) async {
    final gateway = queueGateway(queuePaused: true);
    await pumpBatch(tester, gateway);

    expect(find.text('Queue (paused - nothing new starts)'), findsOneWidget);
    await tester.tap(find.byTooltip('Resume the queue'));
    await tester.pumpAndSettle();
    final index = gateway.methodsCalled.indexOf('queue.set_paused');
    expect(index, isNonNegative);
    expect(gateway.paramsByCall[index], {'paused': false});
  });

  testWidgets('clearing only removes finished jobs', (tester) async {
    final gateway = queueGateway(jobs: [
      fakeQueueJobJson(id: 'q-a', priority: 0, message: 'Queued'),
      fakeQueueJobJson(
        id: 'q-done',
        status: 'completed',
        message: 'Done',
        finishedAt: '2026-10-05T12:00:30Z',
      ),
    ]);
    await pumpBatch(tester, gateway);

    expect(find.text('Clear 1 done'), findsOneWidget);
    await tester.tap(find.text('Clear 1 done'));
    await tester.pumpAndSettle();
    expect(gateway.methodsCalled, contains('queue.clear'));
  });

  testWidgets('an empty queue says so honestly', (tester) async {
    await pumpBatch(tester, queueGateway());

    expect(
      find.textContaining('The queue is empty.'),
      findsOneWidget,
    );
    expect(find.text('Add work'), findsOneWidget);
  });

  testWidgets('queues every selected clip of a project in one call',
      (tester) async {
    final gateway = queueGateway(projects: [projectWithMedia()]);
    await pumpBatch(tester, gateway,
        extra: {'clips.get': {'clips': clipsDocument()}});

    await tester.tap(find.text('Add work'));
    await tester.pumpAndSettle();
    // Open the project dropdown before picking the project.
    await tester.tap(find.byType(DropdownButtonFormField<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Interview Source').last);
    await tester.pumpAndSettle();

    expect(find.text('Queue 2 render(s)'), findsOneWidget);
    await tester.tap(find.text('Queue 2 render(s)'));
    await tester.pumpAndSettle();

    final index = gateway.methodsCalled.indexOf('queue.enqueue');
    expect(index, isNonNegative);
    final items = gateway.paramsByCall[index]!['items'] as List;
    expect(items, hasLength(2));
    final first = items.first as Map;
    expect(first['type'], 'render');
    expect(first['project_id'], 'p1');
    expect((first['params'] as Map)['clip_id'], 'c001');
    // media_seconds is an enqueue-time estimate for the ETA only.
    expect((first['params'] as Map)['media_seconds'], 8.0);
    expect(((items.last as Map)['params'] as Map)['clip_id'], 'c002');
  });

  testWidgets('offers other job types for the same project', (tester) async {
    final gateway = queueGateway(projects: [projectWithMedia()]);
    await pumpBatch(tester, gateway);

    await tester.tap(find.text('Add work'));
    await tester.pumpAndSettle();
    await tester.tap(find.byType(DropdownButtonFormField<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Interview Source').last);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Render edit').last);
    await tester.pumpAndSettle();
    expect(
      find.textContaining('Every enabled segment of the current edit'),
      findsOneWidget,
    );

    await tester.tap(find.text('Queue 1 job'));
    await tester.pumpAndSettle();
    final index = gateway.methodsCalled.indexOf('queue.enqueue');
    expect((gateway.paramsByCall[index]!['items'] as List).first,
        {'type': 'edit_render', 'project_id': 'p1', 'params': <String, dynamic>{}});
  });
}
