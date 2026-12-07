import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';

import 'package:ai_clipper/engine/protocol.dart';
import 'package:ai_clipper/state/app_state.dart';
import 'package:ai_clipper/ui/pages/auto_clipper_page.dart';
import 'package:ai_clipper/ui/pages/video_review_page.dart';

import 'fakes.dart';

Future<AppState> pumpPage(
  WidgetTester tester,
  FakeGateway gateway,
  Widget page,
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
      child: MaterialApp(home: page),
    ),
  );
  await tester.pumpAndSettle();
  addTearDown(() async {
    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
    // A pipeline run can still be polling the queue; cancel its timer so the
    // test binding is not left with a pending timer.
    state.dispose();
  });
  return state;
}

void main() {
  // ---------------------------------------------------------------- AI Auto Clipper
  group('AI Auto Clipper', () {
    testWidgets('one-button workflow: select-first, huge action, defaults',
        (tester) async {
      final gateway = FakeGateway();
      await pumpPage(tester, gateway, AutoClipperPage(onReview: () {}));

      expect(find.text('START AI PROCESSING'), findsOneWidget);
      expect(find.text('Drop your video here'), findsOneWidget);
      expect(find.text('Select Video'), findsOneWidget);

      // No video chosen yet: the primary button must be disabled, not fail.
      final button = tester.widget<FilledButton>(
        find.widgetWithText(FilledButton, 'START AI PROCESSING'),
      );
      expect(button.onPressed, isNull);
      expect(gateway.methodsCalled, isNot(contains('oneclick.start')));
    });

    testWidgets('one-click start goes through the engine pipeline and uses '
        'model defaults', (tester) async {
      final gateway = FakeGateway();
      gateway.responses['oneclick.start'] = {
        'project': {
          'id': 'p9',
          'name': 'Demo',
          'status': 'ready',
          'created_at': '2026-10-18T00:00:00Z',
          'updated_at': '2026-10-18T00:00:00Z',
        },
        'jobs': [fakeQueueJobJson(type: 'autoproduce', projectId: 'p9')],
      };
      final state = await pumpPage(
          tester, gateway, AutoClipperPage(onReview: () {}));

      final error = await state.startOneClick(
        name: 'Demo',
        sourcePath: r'C:fake\source.mp4'.replaceFirst('C:fake', r'C:\fake'),
        maxClips: 10,
        options: {
          'captions': true,
          'caption_preset': 'clean',
          'reframe': 'auto',
          'scorer': 'heuristic',
        },
      );
      expect(error, isNull);
      expect(gateway.methodsCalled, contains('oneclick.start'));
      final call = gateway.methodsCalled.indexOf('oneclick.start');
      final params = gateway.paramsByCall[call]!;
      expect(params['max_clips'], 10);
      expect(params['scorer'], 'heuristic');
      expect(params['caption_preset'], 'clean');
      expect(params['reframe'], 'auto');

      // The job lives in the queue, not jobs.list: the page must still show
      // the pipeline immediately (no waiting for the first job.update event).
      expect(state.pipelineJob, isNotNull);
      // The active stage rows animate by design, so pump fixed frames rather
      // than waiting for the tree to settle.
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.text('AI PROCESSING'), findsOneWidget);
      expect(find.text('START AI PROCESSING'), findsNothing);

      // Cancel is wired to the job id (the engine routes queue jobs too).
      await tester.tap(find.text('Cancel'));
      await tester.pump(const Duration(milliseconds: 300));
      final cancelCall = gateway.methodsCalled.indexOf('jobs.cancel');
      expect(cancelCall, isNot(-1));
      expect(gateway.paramsByCall[cancelCall], {'id': 'q-1'});
    });

    testWidgets(
        'Start another video: setup returns, new job starts, previous job '
        'and results survive', (tester) async {
      // ---------- VIDEO A: complete a one-click job ----------
      final gateway = FakeGateway();
      gateway.responses['projects.list'] = {
        'projects': [
          {
            'id': 'p-a',
            'name': 'Video A',
            'status': 'ready',
            'created_at': '2026-10-18T00:00:00Z',
            'updated_at': '2026-10-18T00:00:00Z',
          },
        ],
      };
      gateway.responses['oneclick.start'] = {
        'project': {
          'id': 'p-a',
          'name': 'Video A',
          'status': 'ready',
          'created_at': '2026-10-18T00:00:00Z',
          'updated_at': '2026-10-18T00:00:00Z',
        },
        'jobs': [fakeQueueJobJson(id: 'q-a', type: 'autoproduce', projectId: 'p-a')],
      };
      final completedJobA = fakeQueueJobJson(
        id: 'q-a',
        type: 'autoproduce',
        projectId: 'p-a',
        status: 'completed',
        progress: 100.0,
        finishedAt: '2026-10-18T00:10:00Z',
      )
        ..['result'] = {
          'clips_found': 3,
          'rendered': [
            {'clip_id': 'c-2', 'status': 'completed', 'qc_summary': 'ok'},
          ],
          'failed': [],
          'compliance_verdict': 'passed',
        };
      // The queue service keeps the full history in its DB, so queue.list
      // returns recent finished jobs too.
      gateway.responses['queue.list'] =
          fakeQueueOverviewJson(jobs: [completedJobA]);
      final state = await pumpPage(
          tester, gateway, AutoClipperPage(onReview: () {}));

      await state.startOneClick(
        name: 'Video A',
        sourcePath: r'C:\fake\a.mp4',
        maxClips: 10,
        options: {
          'captions': true,
          'caption_preset': 'clean',
          'reframe': 'auto',
          'scorer': 'heuristic',
        },
      );
      // The engine reports job A as finished, with real results attached.
      gateway.emitEvent('job.update', fakeQueueJobJson(
        id: 'q-a',
        type: 'autoproduce',
        projectId: 'p-a',
        status: 'completed',
        progress: 100.0,
        finishedAt: '2026-10-18T00:10:00Z',
      )..['result'] = {
        'clips_found': 3,
        'rendered': [
          {'clip_id': 'c-2', 'status': 'completed', 'qc_summary': 'ok'},
        ],
        'failed': [],
        'compliance_verdict': 'passed',
      });
      await tester.pumpAndSettle();
      expect(find.text('AI PROCESSING COMPLETE'), findsOneWidget);
      expect(find.textContaining('Clip c-2'), findsOneWidget);
      expect(gateway.methodsCalled.whereType<String>().where((m) => m == 'oneclick.start').length, 1);

      // ---------- START ANOTHER ----------
      await tester.tap(find.text('Start another video'));
      await tester.pumpAndSettle();

      // 1) setup/import state is back for the NEXT video...
      expect(find.text('START AI PROCESSING'), findsOneWidget);
      expect(find.text('Drop your video here'), findsOneWidget);
      // ...progress UI is correctly reset (no result panel left behind).
      expect(find.text('AI PROCESSING COMPLETE'), findsNothing);
      expect(find.textContaining('c-2'), findsNothing);

      // 4-6) VIDEO B: select + start a completely new job through the
      // same start path the START AI PROCESSING button uses.
      gateway.responses['projects.list'] = {
        'projects': [
          {
            'id': 'p-a',
            'name': 'Video A',
            'status': 'ready',
            'created_at': '2026-10-18T00:00:00Z',
            'updated_at': '2026-10-18T00:00:00Z',
          },
          {
            'id': 'p-b',
            'name': 'Video B',
            'status': 'ready',
            'created_at': '2026-10-18T00:20:00Z',
            'updated_at': '2026-10-18T00:20:00Z',
          },
        ],
      };
      gateway.responses['oneclick.start'] = {
        'project': {
          'id': 'p-b',
          'name': 'Video B',
          'status': 'ready',
          'created_at': '2026-10-18T00:20:00Z',
          'updated_at': '2026-10-18T00:20:00Z',
        },
        'jobs': [fakeQueueJobJson(id: 'q-b', type: 'autoproduce', projectId: 'p-b')],
      };
      gateway.responses['queue.list'] = fakeQueueOverviewJson(jobs: [
        fakeQueueJobJson(
          id: 'q-b', type: 'autoproduce', projectId: 'p-b',
          status: 'running', progress: 40, message: 'Transcribing audio',
        ),
        completedJobA,
      ]);
      await state.startOneClick(
        name: 'Video B',
        sourcePath: r'C:\fake\b.mp4',
        maxClips: 5,
        options: {
          'captions': true,
          'caption_preset': 'clean',
          'reframe': 'auto',
          'scorer': 'heuristic',
        },
      );
      expect(state.pipelineJobId, 'q-b');
      gateway.emitEvent('job.update', fakeQueueJobJson(
        id: 'q-b', type: 'autoproduce', projectId: 'p-b',
        status: 'running', progress: 40,
        message: 'Transcribing audio',
      ));
      // pumpAndSettle would never finish here: the active stage row shows an
      // indeterminate progress spinner by design, so pump fixed frames.
      await tester.pump(const Duration(milliseconds: 400));

      // 7, 10) the panel now tracks the NEW job: active progress, reset
      // checklist, cancel available.
      expect(find.text('AI PROCESSING'), findsOneWidget);
      expect(find.text('Cancel'), findsOneWidget);
      expect(find.text('AI PROCESSING COMPLETE'), findsNothing);
      expect(find.textContaining('Video A'), findsNothing);
      expect(gateway.methodsCalled.whereType<String>().where((m) => m == 'oneclick.start').length, 2);

      // 8-9) job A and its render still exist: not deleted, not corrupted.
      expect(state.jobs['q-a']?.status, 'completed');
      expect(state.pipelineJobId != 'q-a', isTrue);
      expect(state.projects.any((p) => p.id == 'p-a'), isTrue);
      expect(state.projects.any((p) => p.id == 'p-b'), isTrue);
      expect(state.queueJobs.any((j) => j.id == 'q-a'), isTrue);
      expect(state.queueJobs.any((j) => j.id == 'q-b'), isTrue);
      // Queue history keeps A with its type untouched.
      final aQueueJob = state.queueJobs.firstWhere((j) => j.id == 'q-a');
      expect(aQueueJob.type, 'autoproduce');
      expect(aQueueJob.status, 'completed');
    });
  });

  group('AI Auto Clipper failure', () {
    testWidgets('a failed pipeline stays on screen with its error and Retry',
        (tester) async {
      final gateway = FakeGateway();
      gateway.responses['projects.list'] = {
        'projects': [
          {
            'id': 'p-f',
            'name': 'Broken run',
            'status': 'ready',
            'created_at': '2026-10-18T00:00:00Z',
            'updated_at': '2026-10-18T00:00:00Z',
          },
        ],
      };
      gateway.responses['oneclick.start'] = {
        'project': {
          'id': 'p-f',
          'name': 'Broken run',
          'status': 'ready',
          'created_at': '2026-10-18T00:00:00Z',
          'updated_at': '2026-10-18T00:00:00Z',
        },
        'jobs': [
          fakeQueueJobJson(id: 'q-f', type: 'autoproduce', projectId: 'p-f'),
        ],
      };
      gateway.responses['queue.list'] = fakeQueueOverviewJson(jobs: []);
      gateway.responses['queue.retry'] = {'job': {'id': 'q-f'}};

      final state = await pumpPage(
          tester, gateway, AutoClipperPage(onReview: () {}));
      await state.startOneClick(
        name: 'Broken run',
        sourcePath: r'C:\fake\broken.mp4',
        maxClips: 2,
        options: const {
          'captions': true,
          'caption_preset': 'clean',
          'reframe': 'auto',
          'scorer': 'heuristic',
        },
      );
      await tester.pump(const Duration(milliseconds: 200));
      expect(find.text('AI PROCESSING'), findsOneWidget);

      // The engine crashes the queued job (a real Windows file lock used to do
      // exactly this). The UI must NOT silently fall back to the import view.
      gateway.emitEvent(
        'job.update',
        fakeQueueJobJson(
          id: 'q-f',
          type: 'autoproduce',
          projectId: 'p-f',
          status: 'failed',
          message: 'Failed',
          error: 'PermissionError: Access is denied: project.json',
          finishedAt: '2026-10-18T00:05:00Z',
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('AI PROCESSING FAILED'), findsOneWidget);
      expect(find.textContaining('PermissionError'), findsOneWidget);
      expect(find.text('START AI PROCESSING'), findsNothing);

      // Retry goes through the real queue action, not a local fake.
      await tester.tap(find.widgetWithText(FilledButton, 'Retry'));
      await tester.pumpAndSettle();
      expect(gateway.methodsCalled.contains('queue.retry'), isTrue);
      expect(state.lastError, isNull);
    });
  });

  // ---------------------------------------------------------------- Video Review
  group('Video Review', () {
    final hubItem = {
      'id': 'r-1',
      'project_id': 'p1',
      'project_name': 'Podcast 42',
      'hub_status': 'ready_review',
      'origin': 'clip',
      'clip_id': 'c-9',
      'output': {'path': r'C:\fake\missing.mp4', 'size_bytes': 900},
      'created_at': '2026-10-18T10:00:00Z',
      'qc': {},
      'clip': {'start': 745.0, 'end': 792.0, 'duration_s': 47.0},
      'review_verdict': '',
      'review_note': '',
      'compliance': {'verdict': 'pass', 'publish_ready': true},
      'clip_info': {
        'score': 92,
        'components': {'hook': 94},
        'reason': 'strong opener',
        'text_preview': 'Why most people fail at this',
      },
      'published': null,
    };

    testWidgets('statuses, filters and score come from engine rows only',
        (tester) async {
      final gateway = FakeGateway();
      gateway.responses['reviewhub.list'] = {
        'items': [hubItem]
      };
      await pumpPage(tester, gateway, VideoReviewPage());

      expect(gateway.methodsCalled, contains('reviewhub.list'));
      expect(find.text('Ready for review (1)'), findsOneWidget);
      expect(find.text('Approved (0)'), findsOneWidget);
      expect(find.text('AI score 92'), findsOneWidget);
      expect(find.text('Compliance: pass'), findsOneWidget);
    });

    testWidgets('detail shows real transcript context + safe actions, '
        'and approving persists through reviewhub.decide', (tester) async {
      final gateway = FakeGateway();
      gateway.responses['reviewhub.list'] = {
        'items': [hubItem]
      };
      await pumpPage(tester, gateway, VideoReviewPage());

      // The output file does not exist in the test environment, so playback
      // shows the honest missing-file placeholder; details remain usable.
      await tester.tap(find.text('Why most people fail at this'));
      await tester.pumpAndSettle();

      expect(find.text('Clip details'), findsOneWidget);
      expect(find.textContaining('File not found at:'), findsOneWidget);
      expect(find.textContaining('strong opener'), findsNothing);

      await tester.tap(find.text('Approve'));
      await tester.pumpAndSettle();

      final call =
          gateway.methodsCalled.indexOf('reviewhub.decide');
      expect(call, isNot(-1));
      expect(gateway.paramsByCall[call], {
        'render_id': 'r-1',
        'decision': 'approved',
        'reviewer': 'user',
        'note': '',
      });
    });

    testWidgets('a refused decision keeps the detail page open and shows the '
        'engine error', (tester) async {
      final gateway = FakeGateway();
      gateway.responses['reviewhub.list'] = {
        'items': [hubItem]
      };
      gateway.errors['reviewhub.decide'] =
          const RpcError('NOT_FOUND', 'Unknown render: r-1');
      final state =
          await pumpPage(tester, gateway, VideoReviewPage());

      await tester.tap(find.text('Why most people fail at this'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Approve'));
      await tester.pumpAndSettle();

      // The engine refused: popping would hide the failure and imply success.
      expect(find.text('Clip details'), findsOneWidget);
      expect(state.lastError, contains('Unknown render'));
    });
  });
}
