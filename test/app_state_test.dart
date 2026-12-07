import 'package:flutter_test/flutter_test.dart';
import 'package:ai_clipper/engine/launch.dart';
import 'package:ai_clipper/engine/protocol.dart';
import 'package:ai_clipper/models/models.dart';
import 'package:ai_clipper/state/app_state.dart';

import 'fakes.dart';

class ThrowingGateway extends FakeGateway {
  @override
  Future<void> start() async {
    throw EngineLaunchException('Python 3 not found on PATH');
  }
}

AppState makeState(FakeGateway gateway, Map<String, Map<String, dynamic>> responses) {
  gateway.responses.addAll(responses);
  return AppState(gateway: gateway);
}

void main() {
  Map<String, Map<String, dynamic>> standardResponses() => {
        'engine.info': fakeEngineInfoJson(),
        'settings.get': {'settings': fakeSettingsJson()},
        'system.info': fakeSystemInfoJson(),
        'projects.list': {'projects': <dynamic>[]},
        'storage.stats': {
          'data_root': r'C:\fake\workspace',
          'per_dir': [
            {'name': 'projects', 'bytes': 12, 'files': 1},
            {'name': 'cache', 'bytes': 0, 'files': 0},
          ],
          'total_bytes': 12,
          'disk': {'total_bytes': 100, 'free_bytes': 77},
        },
        'diag.run': fakeDiagJson(),
      };

  test('initialize starts gateway and loads core data', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, standardResponses());

    final ok = await state.initialize();

    expect(ok, isTrue);
    expect(gateway.startCalled, isTrue);
    expect(state.engineInfo?.engineVersion, '0.1.0');
    expect(state.settings?.dataRoot, r'C:\fake\workspace');
    expect(state.systemInfo?.gpus.first.name, 'NVIDIA GeForce RTX 2050');
    expect(state.storageStats?.freeBytes, 77);
    expect(state.projects, isEmpty);
    expect(state.lastError, isNull);
  });

  test('initialize reports launch failure with message', () async {
    final state = AppState(gateway: ThrowingGateway());

    final ok = await state.initialize();

    expect(ok, isFalse);
    expect(state.lastError, contains('Python 3 not found'));
    expect(state.initializing, isFalse);
  });

  test('createProject calls engine and refreshes list', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, standardResponses());
    await state.initialize();

    gateway.responses['projects.list'] = {
      'projects': [
        {
          'id': 'p1',
          'name': 'Test Project',
          'status': 'created',
          'notes': '',
          'created_at': '2026-10-04T00:00:00.000000Z',
          'updated_at': '2026-10-04T00:00:00.000000Z',
        }
      ],
    };

    final ok = await state.createProject('Test Project');

    expect(ok, isTrue);
    final createIndex = gateway.methodsCalled.indexOf('projects.create');
    expect(createIndex, isNot(-1));
    expect(gateway.paramsByCall[createIndex], {'name': 'Test Project'});
    expect(state.projects.single.name, 'Test Project');
  });

  test('saveSettings sends updates map to engine', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, standardResponses());
    await state.initialize();

    final updated = AppSettings(
      dataRoot: r'C:\new\root',
      logLevel: 'DEBUG',
      allowGpu: false,
      pythonPath: '',
      ffmpegPath: '',
      ffprobePath: '',
      theme: 'light',
    );
    final ok = await state.saveSettings(updated);

    expect(ok, isTrue);
    final updateIndex = gateway.methodsCalled.indexOf('settings.update');
    final params = gateway.paramsByCall[updateIndex]!;
    expect(params['updates']['log_level'], 'DEBUG');
    expect(params['updates']['allow_gpu'], isFalse);
    expect(params['updates']['theme'], 'light');
    expect(state.settings?.logLevel, 'INFO'); // engine echoes old value in fixture
  });

  test('saveSettings sends the framing defaults to the engine', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, standardResponses());
    await state.initialize();

    final updated = AppSettings(
      dataRoot: r'C:\new\root',
      logLevel: 'INFO',
      allowGpu: true,
      pythonPath: '',
      ffmpegPath: '',
      ffprobePath: '',
      theme: 'system',
      framingStyle: 'preserve',
      contentPreset: 'two_person',
    );
    expect(await state.saveSettings(updated), isTrue);

    final params = gateway
        .paramsByCall[gateway.methodsCalled.indexOf('settings.update')]!;
    // The same tokens the engine validates; not display labels.
    expect(params['updates']['framing_style'], 'preserve');
    expect(params['updates']['content_preset'], 'two_person');
    expect(state.settings?.framingStyle, 'smart'); // engine echoes fixture
  });

  test('updateProjectFraming persists the choice on the project', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, standardResponses());
    await state.initialize();
    gateway.responses['projects.update'] = {
      'project': {
        'id': 'p1',
        'name': 'Test Project',
        'status': 'created',
        'notes': '',
        'created_at': '2026-10-04T00:00:00.000000Z',
        'updated_at': '2026-10-04T00:00:00.000000Z',
        'framing': {'style': 'fullscreen', 'content_preset': 'gameplay'},
      },
    };

    final ok = await state.updateProjectFraming('p1',
        style: 'fullscreen', contentPreset: 'gameplay');

    expect(ok, isTrue);
    final params =
        gateway.paramsByCall[gateway.methodsCalled.indexOf('projects.update')]!;
    expect(params['id'], 'p1');
    expect(params['updates']['framing'],
        {'style': 'fullscreen', 'content_preset': 'gameplay'});
    // The refreshed project is what the UI reads back, so the dropdown and the
    // engine agree until the next edit.
    expect(state.projectDetails['p1']?.framingStyle, 'fullscreen');
    expect(state.projectDetails['p1']?.contentPreset, 'gameplay');
  });

  test('runDiagnostics parses report', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, standardResponses());
    await state.initialize();

    await state.runDiagnostics();

    expect(state.diagnostics, isNotNull);
    expect(state.diagnostics!.checks, hasLength(2));
    expect(state.diagnostics!.checks.first.status, CheckStatus.pass);
    expect(state.diagnostics!.summary.fail, 1);
  });

  test('refreshVisionInfo parses the YuNet status honestly', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {
      'vision.info': fakeVisionInfoJson(),
    });

    await state.refreshVisionInfo();

    expect(state.visionInfo, isNotNull);
    expect(state.visionInfo!.importOk, isTrue);
    expect(state.visionInfo!.licence, 'MIT');
    expect(state.visionInfo!.modelFile, 'face_detection_yunet_2023mar.onnx');
    expect(state.visionInfo!.ready, isTrue,
        reason: 'present + size match + sha256 verified means reframing can run');
  });

  test('VisionInfo.ready is false when the model is only installed', () {
    final notDownloaded = fakeVisionInfoJson()
      ..['model_present'] = false
      ..['size_matches'] = false
      ..['sha256_verified'] = false;
    expect(VisionInfo.fromJson(notDownloaded).ready, isFalse);
  });

  test('loadRenders parses renders.list into newest-first records', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {
      'renders.list': {
        'renders': [fakeRenderJson()],
      },
    });

    final renders = await state.loadRenders('p1');

    expect(renders, hasLength(1));
    final render = renders.first;
    expect(render.id, 'r-20261005120000-c001');
    expect(render.clipId, 'c001');
    expect(render.status, 'completed');
    expect(render.qc.passed, isTrue);
    expect(render.qc.summary, startsWith('1080x1920'));
    expect(render.reframeMode, 'face');
    expect(render.captionPreset, 'clean');
    expect(render.captionEvents, 7);
    expect(render.fileName, 'r-20261005120000-c001.mp4');
    expect(render.sizeLabel, '2.9 MB');
  });

  test('loadRenders treats NOT_FOUND as an empty list, not an error', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, const {});
    gateway.errors['renders.list'] =
        RpcError('NOT_FOUND', 'No renders yet', null);

    final renders = await state.loadRenders('p1');

    expect(renders, isEmpty);
    expect(state.renders['p1'], isEmpty);
    expect(state.lastError, isNull);
  });

  test('startRender sends clip_id and options, never clip timing', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {'jobs.list': {'jobs': <dynamic>[]}});

    final ok = await state.startRender(
      'p1',
      'c001',
      captionPreset: 'bold',
      reframe: 'face',
    );

    expect(ok, isTrue);
    final index = gateway.methodsCalled.indexOf('render.start');
    final params = gateway.paramsByCall[index]!;
    expect(params['project_id'], 'p1');
    expect(params['clip_id'], 'c001');
    expect(params.containsKey('clip'), isFalse,
        reason: 'the engine resolves the clip server-side');
    final options = params['options'] as Map<String, dynamic>;
    expect(options['caption_preset'], 'bold');
    expect(options['reframe'], 'face');
    expect(options['captions'], isTrue);
  });

  test('startRender surfaces an engine rejection in lastError', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, const {});
    gateway.errors['render.start'] =
        RpcError('JOB_ALREADY_RUNNING', 'Another job is running', null);

    final ok = await state.startRender('p1', 'c001');

    expect(ok, isFalse);
    expect(state.lastError, contains('Could not start render'));
  });

  test('the first engine.ready does not trigger a reload race', () async {
    // The gateway emits engine.ready while it is still `starting`, so a
    // reload fired from the first ready would call a not-yet-running engine.
    final gateway = FakeGateway();
    final state = makeState(gateway, standardResponses());

    final initializing = state.initialize();
    gateway.emitEvent('engine.ready', {'engine_version': '0.1.0', 'pid': 1});
    await pumpEventQueue();
    expect(await initializing, isTrue);

    // The gateway must not be re-polled by the initial ready event.
    expect(gateway.methodsCalled.where((m) => m == 'system.info'), hasLength(1),
        reason: 'initialize() already loads this; engine.ready must not redo it');
    expect(state.lastError, isNull);
  });

  test('a later engine.ready does refresh everything', () async {
    // Simulates a crash + restart: the second ready must reload state.
    final gateway = FakeGateway();
    final state = makeState(gateway, standardResponses());
    final initializing = state.initialize();
    // The real gateway emits ready during start(); mirror that here.
    gateway.emitEvent('engine.ready', {'engine_version': '0.1.0', 'pid': 1});
    await initializing;
    final before = gateway.methodsCalled.where((m) => m == 'system.info').length;

    gateway.emitEvent('engine.ready', {'engine_version': '0.1.0', 'pid': 2});
    await pumpEventQueue();

    expect(gateway.methodsCalled.where((m) => m == 'system.info').length,
        greaterThan(before),
        reason: 'a restarted engine must bring the UI back in sync');
  });

  test('RPC error surfaces in lastError and returns failure', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, standardResponses());
    await state.initialize();

    gateway.errors['projects.create'] =
        const RpcError('INVALID_PARAMS', 'name is required');

    final ok = await state.createProject('');

    expect(ok, isFalse);
    expect(state.lastError, contains('INVALID_PARAMS'));
  });

  // ---------------------------------------------------------------- Phase 5
  test('loadEdl parses the edit document', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {'edit.get': {'edl': fakeEdlJson()}});

    final edit = await state.loadEdl('p1');

    expect(edit, isNotNull);
    expect(edit!.segmentCount, 2);
    expect(edit.enabledCount, 1);
    expect(edit.totalDurationS, 4.0);
    expect(edit.canUndo, isTrue);
    expect(edit.canRedo, isFalse);
    expect(edit.segments.first.cropMode, 'manual');
    expect(edit.segments.first.cropXNorm, 0.25);
    expect(edit.segments.first.overlays.single.text, 'HOOK');
    expect(edit.segments.first.audioGainDb, -6.0);
    expect(edit.segments.last.enabled, isFalse);
    expect(edit.enabledSegments, hasLength(1));
  });

  test('loadEdl on a project with no edit is empty, not an error', () async {
    final gateway = FakeGateway();
    final state =
        makeState(gateway, {'edit.get': {'edl': fakeEmptyEdlJson()}});

    final edit = await state.loadEdl('p1');

    expect(edit!.isEmpty, isTrue);
    expect(edit.canRender, isFalse);
    expect(state.lastError, isNull);
  });

  test('applyEdl sends the operations and stores the result', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {
      'edit.apply': {'edl': fakeEdlJson()},
      'review.get': {'review': fakeReviewJson(status: 'not_reviewed')},
    });

    final ok = await state.applyEdl('p1', [
      {
        'op': 'add',
        'args': {'clip_id': 'c001', 'start': 0, 'end': 4},
      },
    ]);

    expect(ok, isTrue);
    final index = gateway.methodsCalled.indexOf('edit.apply');
    final params = gateway.paramsByCall[index]!;
    expect(params['project_id'], 'p1');
    expect((params['operations'] as List), hasLength(1));
    expect(state.editFor('p1')!.segmentCount, 2);
    expect(state.editing, isFalse);
  });

  test('applyEdl with no operations does nothing', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, const {});

    final ok = await state.applyEdl('p1', []);

    expect(ok, isFalse);
    expect(gateway.methodsCalled.contains('edit.apply'), isFalse);
  });

  test('applyEdl surfaces an engine rejection', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, const {});
    gateway.errors['edit.apply'] = const RpcError(
        'INVALID_PARAMS', 'Segment 0.00-999.00s falls outside the source');

    final ok = await state.applyEdl('p1', [
      {
        'op': 'trim',
        'args': {'segment_id': 's001', 'start': 0, 'end': 999},
      },
    ]);

    expect(ok, isFalse);
    expect(state.lastError, contains('INVALID_PARAMS'));
    expect(state.editing, isFalse);
  });

  test('undo and redo call the engine and replace the edit', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {
      'edit.undo': {'edl': fakeEmptyEdlJson()},
      'edit.redo': {'edl': fakeEdlJson()},
    });

    expect(await state.undoEdit('p1'), isTrue);
    expect(state.editFor('p1')!.isEmpty, isTrue);
    expect(await state.redoEdit('p1'), isTrue);
    expect(state.editFor('p1')!.segmentCount, 2);
  });

  test('undo without history reports the engine error', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, const {});
    gateway.errors['edit.undo'] =
        const RpcError('NOTHING_TO_UNDO', 'Nothing to undo');

    expect(await state.undoEdit('p1'), isFalse);
    expect(state.lastError, contains('Nothing to undo'));
  });

  test('startEditRender starts the edit_render job', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {'jobs.list': {'jobs': <dynamic>[]}});

    final ok = await state.startEditRender('p1');

    expect(ok, isTrue);
    final index = gateway.methodsCalled.indexOf('edit.render.start');
    expect(gateway.paramsByCall[index], {'project_id': 'p1'});
    expect(gateway.methodsCalled.contains('jobs.list'), isTrue);
  });

  test('loadReview reports compliance honestly as not evaluated', () async {
    final gateway = FakeGateway();
    final state =
        makeState(gateway, {'review.get': {'review': fakeReviewJson()}});

    final review = await state.loadReview('p1');

    expect(review!.isApproved, isTrue);
    expect(review.complianceStatus, 'not_evaluated');
    expect(review.complianceEvaluated, isFalse);
    expect(review.renderBlockers, isNotEmpty);
    expect(review.canPublish, isFalse,
        reason: 'an approved cut cannot publish before compliance exists');
  });

  test('decideReview sends reviewer and note, then re-reads the review',
      () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {
      'review.decide': {'edl': fakeEdlJson()},
      'review.get': {'review': fakeReviewJson(status: 'sent_back')},
    });

    final ok = await state.decideReview(
      'p1',
      decision: 'sent_back',
      reviewer: 'casey',
      note: 'fix the crop',
    );

    expect(ok, isTrue);
    final index = gateway.methodsCalled.indexOf('review.decide');
    final params = gateway.paramsByCall[index]!;
    expect(params['decision'], 'sent_back');
    expect(params['reviewer'], 'casey');
    expect(params['note'], 'fix the crop');
    expect(state.reviewFor('p1')!.status, 'sent_back');
  });

  test('decideReview surfaces a rejected decision', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, const {});
    gateway.errors['review.decide'] =
        const RpcError('INVALID_PARAMS', 'reviewer is required');

    final ok = await state.decideReview('p1',
        decision: 'approved', reviewer: '   ');

    expect(ok, isFalse);
    expect(state.lastError, contains('reviewer is required'));
  });

  test('loadThumbnail parses the extracted frame', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {
      'media.thumbnail': {
        'thumbnail': {'path': r'C:\fake\workspace\cache\thumbs\a.jpg', 'at_s': 2.0, 'width': 540},
      },
    });

    final thumb = await state.loadThumbnail(r'C:\fake\out.mp4', atS: 2);

    expect(thumb!.path, endsWith('a.jpg'));
    expect(thumb.atS, 2.0);
    final index = gateway.methodsCalled.indexOf('media.thumbnail');
    expect(gateway.paramsByCall[index]!['at_s'], 2.0);
  });

  test('loadThumbnail failure is reported, never faked', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, const {});
    gateway.errors['media.thumbnail'] =
        const RpcError('INVALID_PARAMS', 'Thumbnails can only be taken ...');

    final thumb = await state.loadThumbnail(r'C:\outside.mp4');

    expect(thumb, isNull);
    expect(state.lastError, contains('Preview unavailable'));
  });

  test('renders from the editor are flagged as such', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {
      'renders.list': {
        'renders': [fakeEditorRenderJson(), fakeRenderJson()],
      },
    });

    final renders = await state.loadRenders('p1');

    expect(renders, hasLength(2));
    expect(renders.first.fromEditor, isTrue);
    expect(renders.last.fromEditor, isFalse);
  });

  test('deleteProject moves to trash via engine call', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, standardResponses());
    await state.initialize();
    state.projects = [
      ProjectSummary(
        id: 'p1',
        name: 'Test',
        status: 'created',
        notes: '',
        createdAt: '',
        updatedAt: '',
      ),
    ];

    final ok = await state.deleteProject(state.projects.single);

    expect(ok, isTrue);
    final deleteIndex = gateway.methodsCalled.indexOf('projects.delete');
    expect(gateway.paramsByCall[deleteIndex], {'id': 'p1'});
  });
  // ------------------------------------------------------- Phase 6: batch
  test('refreshQueue loads jobs, pause flag and measured stats', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {
      'queue.list': fakeQueueOverviewJson(
        jobs: [
          fakeQueueJobJson(id: 'q-run', status: 'running', progress: 42.0),
          fakeQueueJobJson(id: 'q-next', priority: 1, message: 'Queued'),
          fakeQueueJobJson(
            id: 'q-done',
            status: 'completed',
            attempts: 1,
            workS: 8.5,
            mediaS: 30.0,
            speedX: 3.53,
            finishedAt: '2026-10-05T12:00:30Z',
          ),
          fakeQueueJobJson(
            id: 'q-bad',
            status: 'failed',
            attempts: 2,
            error: 'Unknown clip ghost',
            errorCode: 'NOT_FOUND',
            finishedAt: '2026-10-05T12:00:20Z',
          ),
        ],
        runningId: 'q-run',
        stats: fakeQueueStatsJson(),
      ),
    });

    final overview = await state.refreshQueue();

    expect(overview, isNotNull);
    expect(state.queueJobs, hasLength(4));
    expect(state.queueRunningId, 'q-run');
    expect(state.queuePaused, isFalse);
    expect(state.queueDbPath, endsWith('queue.db'));
    expect(state.queueStats!.speedLabel, '3.47× realtime');
    // A measured job reports its own speed; a queued one reports nothing.
    final done = state.queueJobs.firstWhere((j) => j.id == 'q-done');
    expect(done.speedX, 3.53);
    expect(done.speedLabel, '3.53× realtime');
    expect(done.workS, 8.5);
    expect(done.mediaS, 30.0);
    final next = state.queueJobs.firstWhere((j) => j.id == 'q-next');
    expect(next.speedLabel, isNull);
    expect(next.canRetry, isFalse);
    final bad = state.queueJobs.firstWhere((j) => j.id == 'q-bad');
    expect(bad.canRetry, isTrue);
    expect(bad.errorCode, 'NOT_FOUND');
  });

  test('job.update events merge into the queue in run order', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {
      'queue.list': fakeQueueOverviewJson(jobs: [
        fakeQueueJobJson(id: 'q-b', priority: 1),
        fakeQueueJobJson(id: 'q-a', priority: 0),
      ]),
    });
    await state.refreshQueue();
    expect(state.queueJobs.map((j) => j.id), ['q-a', 'q-b']);

    gateway.emitEvent('job.update', fakeQueueJobJson(
      id: 'q-a',
      status: 'running',
      progress: 10.0,
      message: 'Encoding (FFmpeg)...',
    ));
    await Future<void>.delayed(Duration.zero);

    expect(state.queueJobs.first.id, 'q-a');
    expect(state.queueJobs.first.status, 'running');
    // Queue jobs are also visible through the shared job map.
    expect(state.jobs['q-a']!.status, 'running');
  });

  test('queue.update event carries the pause flag and stats', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {'queue.list': fakeQueueOverviewJson()});
    await state.refreshQueue();

    gateway.emitEvent('queue.update', {
      'queue_paused': true,
      'running_id': null,
      'stats': fakeQueueStatsJson(speedX: 1.7, completed: 1, failed: 0, queued: 2),
    });
    await Future<void>.delayed(Duration.zero);

    expect(state.queuePaused, isTrue);
    expect(state.queueStats!.speedLabel, '1.70× realtime');
    expect(state.queueStats!.countOf('queued'), 2);
    expect(state.queueStats!.countOf('failed'), 0);
  });

  test('enqueueQueue sends every requested item in one call', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {'queue.list': fakeQueueOverviewJson()});

    final ok = await state.enqueueQueue([
      QueueRequest(type: 'render', projectId: 'p1', params: {'clip_id': 'c1', 'media_seconds': 8.0}),
      QueueRequest(type: 'render', projectId: 'p1', params: {'clip_id': 'c2'}),
      QueueRequest(type: 'edit_render', projectId: 'p2'),
    ]);

    expect(ok, isTrue);
    final index = gateway.methodsCalled.indexOf('queue.enqueue');
    expect(index, isNonNegative);
    final items = gateway.paramsByCall[index]!['items'] as List;
    expect(items, hasLength(3));
    expect((items[0] as Map)['type'], 'render');
    expect(((items[0] as Map)['params'] as Map)['clip_id'], 'c1');
    expect((items[2] as Map)['project_id'], 'p2');
  });

  test('enqueueQueue refuses an empty batch without calling the engine',
      () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {});

    expect(await state.enqueueQueue([]), isFalse);
    expect(gateway.methodsCalled.contains('queue.enqueue'), isFalse);
  });

  test('pause/resume/cancel/retry/reorder use the queue methods', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {'queue.list': fakeQueueOverviewJson()});

    expect(await state.pauseQueueJob('q-1'), isTrue);
    expect(await state.resumeQueueJob('q-1'), isTrue);
    expect(await state.cancelQueueJob('q-1'), isTrue);
    expect(await state.retryQueueJob('q-1'), isTrue);
    expect(await state.reorderQueueJob('q-1', 2), isTrue);

    expect(gateway.methodsCalled, containsAllInOrder([
      'queue.pause',
      'queue.resume',
      'queue.cancel',
      'queue.retry',
      'queue.reorder',
    ]));
    final reorderIndex = gateway.methodsCalled.indexOf('queue.reorder');
    expect(gateway.paramsByCall[reorderIndex], {'id': 'q-1', 'position': 2});
  });

  test('queue control errors surface as messages, not exceptions', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {'queue.list': fakeQueueOverviewJson()});
    gateway.errors['queue.pause'] = const RpcError(
      'JOB_NOT_PAUSABLE',
      'A completed job cannot be paused',
    );

    expect(await state.pauseQueueJob('q-1'), isFalse);
    expect(state.lastError, contains('JOB_NOT_PAUSABLE'));
  });

  test('setQueuePaused and clear report what the engine did', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {
      'queue.list': fakeQueueOverviewJson(),
      'queue.set_paused': {'queue_paused': true, 'running_id': null},
      'queue.clear': {'removed': 3, 'statuses': ['completed', 'failed', 'cancelled']},
    });

    expect(await state.setQueuePaused(true), isTrue);
    expect(gateway.methodsCalled, contains('queue.set_paused'));

    expect(await state.clearFinishedQueueJobs(), isTrue);
    expect(state.lastNotice, contains('Removed 3'));
  });

  test('refreshQueueStats stores throughput and a live machine reading',
      () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {
      'queue.stats': {
        'stats': fakeQueueStatsJson(speedX: 1.7),
        'system': fakeSystemInfoJson(),
        'queue_paused': false,
        'running_id': 'q-1',
        'db_path': r'C:ake\workspace\queue\queue.db',
      },
    });

    await state.refreshQueueStats();

    expect(state.queueStats!.speedLabel, '1.70× realtime');
    expect(state.queueRunningId, 'q-1');
    expect(state.systemInfo, isNotNull);
    expect(state.systemInfo!.ram.totalMb, isNotNull);
  });

  test('no speed is reported before anything has been measured', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {
      'queue.list': fakeQueueOverviewJson(
        jobs: [fakeQueueJobJson(status: 'running', progress: 90.0)],
        stats: fakeQueueStatsJson(
            speedX: null, completed: 0, failed: 0, queued: 0, running: 1),
      ),
    });

    await state.refreshQueue();

    expect(state.queueStats!.speedX, isNull);
    expect(state.queueStats!.speedLabel, isNull);
    expect(state.queueStats!.etaS, isNull);
    expect(state.queueJobs.single.speedLabel, isNull);
    expect(state.queueJobs.single.progressPct, 90.0);
  });

  // ------------------------------------------------- asset lifecycle actions
  ProjectSummary archivedProject() => ProjectSummary.fromJson(const {
        'id': 'p1',
        'name': 'Archive Me',
        'status': 'archived',
        'notes': '',
        'created_at': '2026-10-04T00:00:00.000000Z',
        'updated_at': '2026-10-04T00:00:00.000000Z',
      });

  test('archive and restore call the engine and refresh the list', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, standardResponses());
    await state.initialize();
    final project = archivedProject();

    expect(await state.archiveProject(project), isTrue);
    expect(gateway.methodsCalled, contains('projects.archive'));
    expect(gateway.paramsByCall.last, isNull); // refreshProjects follows

    expect(await state.restoreProject(project), isTrue);
    expect(gateway.methodsCalled, contains('projects.restore'));
  });

  test('archived projects are flagged so the UI can offer restore', () {
    expect(archivedProject().isArchived, isTrue);
  });

  test('locate returns the real on-disk facts from the engine', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, {
      'projects.locate': {
        'path': r'C:ake\workspace\projects\p1',
        'exists': true,
        'inside_root': true,
        'file_count': 7,
        'size_bytes': 2097152,
      },
    });

    final found = await state.locateProject(archivedProject());

    expect(found, isNotNull);
    expect(found!.exists, isTrue);
    expect(found.fileCount, 7);
    expect(found.sizeLabel, '2.0 MB');
  });

  test('a failed archive surfaces an error instead of pretending success',
      () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, standardResponses());
    gateway.errors['projects.archive'] =
        const RpcError('NOT_FOUND', 'Unknown project');

    expect(await state.archiveProject(archivedProject()), isFalse);
    expect(state.lastError, contains('NOT_FOUND'));
  });

  test('importProject restores a backup and refreshes the project list',
      () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, standardResponses());
    await state.initialize();
    gateway.responses['projects.import'] = {
      'project': {
        'id': 'p-restored',
        'name': 'Restored Project',
        'status': 'ready',
        'notes': '',
        'created_at': '2026-10-04T00:00:00.000000Z',
        'updated_at': '2026-10-04T00:00:00.000000Z',
      },
    };

    final name = await state.importProject(r'C:\Backups\project.zip');

    expect(name, 'Restored Project');
    final index = gateway.methodsCalled.indexOf('projects.import');
    expect(index, isNot(-1));
    expect(gateway.paramsByCall[index], {'path': r'C:\Backups\project.zip'});
    expect(gateway.methodsCalled, contains('projects.list'));
    expect(state.importingProject, isFalse);
    expect(state.lastError, isNull);
  });

  test('a failed import keeps the engine error visible', () async {
    final gateway = FakeGateway();
    final state = makeState(gateway, standardResponses());
    gateway.errors['projects.import'] =
        const RpcError('PROJECT_EXISTS', 'Project already exists');

    final name = await state.importProject(r'C:\Backups\duplicate.zip');

    expect(name, isNull);
    expect(state.importingProject, isFalse);
    expect(state.lastError, contains('PROJECT_EXISTS'));
  });
}
