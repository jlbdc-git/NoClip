import 'dart:async';

import 'package:flutter/foundation.dart';

import 'package:ai_clipper/engine/engine_gateway.dart';
import 'package:ai_clipper/engine/protocol.dart';

/// In-memory EngineGateway for widget/state tests. Returns canned RPC
/// results and records every call. No subprocess is involved.
class FakeGateway extends ChangeNotifier implements EngineGateway {
  FakeGateway();

  @override
  EngineStatus status = EngineStatus.stopped;

  @override
  String? lastError;

  final List<String> logLines = <String>[];
  final List<String> methodsCalled = <String>[];
  final List<Map<String, dynamic>?> paramsByCall = <Map<String, dynamic>?>[];
  bool startCalled = false;
  bool stopCalled = false;
  int restartCount = 0;

  /// Canned results keyed by method name.
  final Map<String, Map<String, dynamic>> responses =
      <String, Map<String, dynamic>>{};

  /// When set, calling that method throws this error instead.
  final Map<String, RpcError> errors = <String, RpcError>{};

  final _eventController = StreamController<EngineEvent>.broadcast();

  @override
  bool get isRunning => status == EngineStatus.running;

  @override
  List<String> get recentLogs => List.unmodifiable(logLines);

  @override
  Stream<EngineEvent> get engineEvents => _eventController.stream;

  void emitEvent(String name, Map<String, dynamic> data) {
    _eventController.add(EngineEvent(name, data));
  }

  @override
  Future<void> start() async {
    startCalled = true;
    status = EngineStatus.running;
    notifyListeners();
  }

  @override
  Future<void> stop() async {
    stopCalled = true;
    status = EngineStatus.stopped;
    notifyListeners();
  }

  @override
  Future<void> restart() async {
    restartCount++;
    status = EngineStatus.running;
    notifyListeners();
  }

  @override
  Future<Map<String, dynamic>> call(
    String method, {
    Map<String, dynamic>? params,
    Duration timeout = const Duration(seconds: 45),
  }) async {
    methodsCalled.add(method);
    paramsByCall.add(params);
    final error = errors[method];
    if (error != null) throw error;
    return responses[method] ?? <String, dynamic>{};
  }
}

/// Minimal engine info fixture matching the engine's real payload shape.
Map<String, dynamic> fakeEngineInfoJson() => {
      'engine_version': '0.1.0',
      'protocol_version': 1,
      'python_version': '3.10.11',
      'python_executable': '/fake/python',
      'pid': 1234,
      'started_at': '2026-10-04T00:00:00Z',
      'uptime_s': 5,
      'data_root': r'C:\fake\workspace',
      'bootstrap_root': r'C:\fake\workspace',
      'psutil_available': true,
    };

Map<String, dynamic> fakeSystemInfoJson() => {
      'cpu': {
        'name': 'Fake Ryzen 7 7435HS',
        'cores_logical': 16,
        'cores_physical': 8,
        'usage_pct': 42.0,
        'freq_mhz': 3000,
      },
      'ram': {
        'total_mb': 24576,
        'used_mb': 12288,
        'available_mb': 12288,
        'usage_pct': 50.0,
      },
      'gpus': [
        {
          'vendor': 'NVIDIA',
          'name': 'NVIDIA GeForce RTX 2050',
          'driver_version': '591.86',
          'vram_total_mb': 4096,
          'vram_used_mb': 512,
          'vram_free_mb': 3584,
          'utilization_pct': 7,
        }
      ],
      'storage': {
        'data_root': r'C:\fake\workspace',
        'volumes': [
          {'mount': r'C:\', 'total_gb': 476.0, 'free_gb': 77.0, 'usage_pct': 83.0}
        ],
      },
      'os': {
        'system': 'Windows',
        'release': '11',
        'version': '10.0.26200',
        'machine': 'AMD64',
        'python': '3.10.11',
      },
      'psutil_available': true,
    };

Map<String, dynamic> fakeDiagJson() => {
      'checks': [
        {
          'name': 'engine',
          'status': 'pass',
          'detail': 'Engine v0.1.0 responding',
          'data': {},
        },
        {
          'name': 'ffmpeg',
          'status': 'fail',
          'detail': 'ffmpeg not found',
          'data': {'fix': 'scoop install ffmpeg'},
        },
      ],
      'summary': {'pass': 1, 'warn': 0, 'fail': 1, 'elapsed_ms': 12},
      'ran_at': '2026-10-04T00:00:00Z',
    };

Map<String, dynamic> fakeSettingsJson() => {
      'data_root': r'C:\fake\workspace',
      'log_level': 'INFO',
      'allow_gpu': true,
      'python_path': '',
      'ffmpeg_path': '',
      'ffprobe_path': '',
      'theme': 'dark',
      'framing_style': 'smart',
      'content_preset': 'general',
    };

/// Phase 4 - `vision.info` with the YuNet model present and verified.
Map<String, dynamic> fakeVisionInfoJson() => {
      'import_ok': true,
      'import_error': null,
      'opencv_version': '4.14.0',
      'repo': 'opencv/opencv_zoo',
      'model_file': 'face_detection_yunet_2023mar.onnx',
      'licence': 'MIT',
      'download_url': 'https://media.githubusercontent.com/media/opencv/opencv_zoo/main/...',
      'expected_size_bytes': 232589,
      'model_present': true,
      'model_size_bytes': 232589,
      'size_matches': true,
      'sha256': '8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4',
      'sha256_verified': true,
      'model_path': r'C:\fake\workspace\models\vision\face_detection_yunet_2023mar.onnx',
      'install_hint': 'python -m pip install -r engine/requirements-vision.txt',
    };

/// Phase 4 - one finished render as returned by `renders.list`.
Map<String, dynamic> fakeRenderJson() => {
      'id': 'r-20261005120000-c001',
      'clip_id': 'c001',
      'created_at': '2026-10-05T12:00:00Z',
      'status': 'completed',
      'elapsed_s': 12.4,
      'output': {
        'path': r'C:\fake\workspace\output\p1\r-20261005120000-c001.mp4',
        'size_bytes': 3_000_000,
      },
      'qc': {
        'passed': true,
        'summary': '1080x1920, 8.0s, 2929 KB',
        'issues': <dynamic>[],
      },
      'plan': {
        'reframe_mode': 'face',
        'framing_style': 'smart',
        'captions': {'enabled': true, 'preset': 'clean', 'events': 7},
      },
    };

/// Phase 5 - `edit.get` with one enabled and one disabled segment.
Map<String, dynamic> fakeEdlJson() => {
      'schema_version': 1,
      'project_id': 'p1',
      'updated_at': '2026-10-05T12:30:00Z',
      'segments': [
        {
          'id': 's001',
          'clip_id': 'c001',
          'source_start': 0.0,
          'source_end': 4.0,
          'duration_s': 4.0,
          'enabled': true,
          'crop': {'mode': 'manual', 'x_norm': 0.25, 'zoom': 1.6},
          'captions': {'enabled': true, 'preset': 'clean'},
          'overlays': [
            {'text': 'HOOK', 'x': 120, 'y': 180, 'size': 72, 'color': 'white'},
          ],
          'audio_gain_db': -6.0,
          'score': 88.0,
        },
        {
          'id': 's002',
          'clip_id': 'c002',
          'source_start': 20.0,
          'source_end': 24.0,
          'duration_s': 4.0,
          'enabled': false,
          'crop': {'mode': 'auto', 'x_norm': 0.5, 'zoom': 1.0},
          'captions': {'enabled': false, 'preset': 'bold'},
          'overlays': <dynamic>[],
          'audio_gain_db': 0.0,
          'score': 71.0,
        },
      ],
      'segment_count': 2,
      'enabled_count': 1,
      'total_duration_s': 4.0,
      'can_undo': true,
      'can_redo': false,
      'review': {
        'status': 'not_reviewed',
        'decided_by': null,
        'decided_at': null,
        'note': '',
        'history': <dynamic>[],
      },
    };

/// Phase 5 - `edit.get` for a project that has not been edited yet.
Map<String, dynamic> fakeEmptyEdlJson() => {
      'schema_version': 1,
      'project_id': 'p1',
      'updated_at': '',
      'segments': <dynamic>[],
      'segment_count': 0,
      'enabled_count': 0,
      'total_duration_s': 0.0,
      'can_undo': false,
      'can_redo': false,
      'review': {'status': 'not_reviewed', 'history': <dynamic>[]},
    };

/// Phase 5 - `review.get`: approved, but compliance honestly not evaluated.
Map<String, dynamic> fakeReviewJson({
  String status = 'approved',
  Map<String, dynamic>? compliance,
}) =>
    {
      'status': status,
      'decided_by': 'casey',
      'decided_at': '2026-10-05T12:40:00Z',
      'note': 'checked the crop',
      'history': [
        {'decision': status, 'reviewer': 'casey', 'at': '2026-10-05T12:40:00Z', 'note': 'checked the crop'},
      ],
      'compliance': compliance ??
          {
            'status': 'not_evaluated',
            'detail': 'Compliance checking arrives in Phase 7. Nothing has been '
                'evaluated, so this render must not be treated as approved for '
                'publishing.',
          },
      'render_blockers': const [
        'Compliance is not evaluated until Phase 7',
      ],
    };

/// Phase 5 - a joined edit render as returned by `renders.list`.
Map<String, dynamic> fakeEditorRenderJson() => {
      'id': 'e-20261005120000',
      'clip_id': null,
      'origin': 'editor',
      'created_at': '2026-10-05T12:45:00Z',
      'status': 'completed',
      'elapsed_s': 21.5,
      'output': {
        'path': r'C:\fake\workspace\output\p1\e-20261005120000.mp4',
        'size_bytes': 2_400_000,
      },
      'qc': {
        'passed': true,
        'summary': '1080x1920, 4.0s, edited from 4.0s',
        'issues': <dynamic>[],
      },
      'plan': {
        'reframe_mode': 'manual',
        'captions': {'enabled': true, 'preset': 'clean', 'events': 6},
      },
    };

/// Phase 6 - one persistent queue job as returned by `queue.list`.
Map<String, dynamic> fakeQueueJobJson({
  String id = 'q-1',
  String type = 'render',
  String projectId = 'p1',
  String status = 'queued',
  double progress = 0,
  String message = 'Queued',
  int priority = 0,
  int attempts = 0,
  double workS = 0,
  double mediaS = 0,
  double? speedX,
  String? error,
  String? errorCode,
  String? finishedAt,
}) =>
    {
      'id': id,
      'type': type,
      'project_id': projectId,
      'status': status,
      'progress_pct': progress,
      'message': message,
      'error': error,
      'error_code': errorCode,
      'result': <String, dynamic>{},
      'created_at': '2026-10-05T12:00:00Z',
      'started_at': '2026-10-05T12:00:05Z',
      'finished_at': finishedAt,
      'cancel_requested': false,
      'origin': 'queue',
      'params': {'clip_id': 'c001'},
      'priority': priority,
      'attempts': attempts,
      'work_s': workS,
      'media_s': mediaS,
      'estimate_s': 8,
      'speed_x': speedX,
      'paused': status == 'paused',
    };

/// Phase 6 - the queue overview returned by `queue.list`.
Map<String, dynamic> fakeQueueOverviewJson({
  List<Map<String, dynamic>>? jobs,
  bool queuePaused = false,
  String? runningId,
  Map<String, dynamic>? stats,
}) =>
    {
      'jobs': jobs ?? <Map<String, dynamic>>[],
      'queue_paused': queuePaused,
      'running_id': runningId,
      'db_path': r'C:\fake\workspace\queue\queue.db',
      'stats': stats ?? fakeQueueStatsJson(),
    };

/// Phase 6 - measured throughput, as reported by `queue.list`/`queue.stats`.
Map<String, dynamic> fakeQueueStatsJson({
  // Null is what the engine sends when nothing has been measured yet; the
  // model must keep it unknown rather than turning it into a number.
  double? speedX = 3.47,
  int completed = 2,
  int failed = 1,
  int queued = 1,
  int paused = 0,
  int running = 0,
  int cancelled = 0,
}) =>
    {
      'counts': {
        'queued': queued,
        'running': running,
        'paused': paused,
        'completed': completed,
        'failed': failed,
        'cancelled': cancelled,
      },
      'total': queued + running + paused + completed + failed + cancelled,
      'pending': queued + paused,
      'completed_media_s': 120.0,
      'completed_work_s': 34.6,
      'total_media_s': 120.0,
      'total_work_s': 34.6,
      'speed_x': speedX,
      'speed_samples': completed,
      'fastest_x': 4.1,
      'slowest_x': 2.9,
      'pending_media_s': 16.0,
      'eta_s': speedX == null || speedX <= 0 ? null : 4.6,
    };

// ---------------------------------------------------------------- Phase 7

/// Phase 7 - a campaign profile as returned by `campaign.list`/`campaign.get`.
Map<String, dynamic> fakeCampaignJson({
  String id = 'cmp-001',
  String name = 'Product Shorts',
  String platform = 'tiktok',
  String authorization = 'own',
  List<dynamic>? projectIds,
}) =>
    {
      'id': id,
      'name': name,
      'platform': platform,
      'durations': [15.0, 30.0],
      'hashtags': ['#fyp', '#demo'],
      'disclosure': '#ad',
      'branding': {'handle': '@demo'},
      'authorization': authorization,
      'notes': '',
      'captions_required': true,
      'project_ids': projectIds ?? <dynamic>['p1'],
      'created_at': '2026-10-05T09:00:00.000000Z',
      'updated_at': '2026-10-05T09:00:00.000000Z',
    };

/// Phase 7 - a compliance report as returned by `compliance.get`/`compliance.run`.
/// Shaped like the engine's real output: one check per rule, an optional
/// override, and a severity-ordered verdict.
Map<String, dynamic> fakeComplianceJson({
  String verdict = 'passed',
  bool publishReady = true,
  List<Map<String, dynamic>>? checks,
  Map<String, dynamic>? override,
}) =>
    {
      'project_id': 'p1',
      'campaign_id': 'cmp-001',
      'campaign_name': 'Product Shorts',
      'render_id': 'e-20261005120000.mp4',
      'verdict': verdict,
      'evaluated_at': '2026-10-05T12:50:00.000000Z',
      'checks': checks ??
          [
            {
              'name': 'render_present',
              'status': 'pass',
              'detail': 'Rendered edit e-20261005120000.mp4 found.',
            },
            {
              'name': 'resolution',
              'status': 'pass',
              'detail': '1080x1920 matches 1080x1920.',
            },
            {
              'name': 'duration',
              'status': 'pass',
              'detail': '30.0s within targets 15.0/30.0 (±2.0s).',
            },
            {
              'name': 'captions',
              'status': 'pass',
              'detail': 'Caption track present (6 events).',
            },
            {
              'name': 'branding',
              'status': 'pass',
              'detail': 'Handle @demo found in overlays.',
            },
            {
              'name': 'disclosure',
              'status': 'warning',
              'detail': 'Disclosure #ad is not part of the rendered video.',
            },
            {
              'name': 'authorization',
              'status': 'pass',
              'detail': "Campaign authorization is 'own'.",
            },
            {
              'name': 'human_review',
              'status': 'pass',
              'detail': 'Edit approved by casey.',
            },
          ],
      'override': override,
      'override_history':
          override == null ? <dynamic>[] : <dynamic>[override],
      'publish_ready': publishReady,
      'detail': 'Verdict passed: 7 pass, 1 warning, 0 human review, 0 fail.',
    };

// ---------------------------------------------------------------- Phase 8

/// Phase 8 - a render as returned by `renders.list`. Defaults to a
/// completed render; pass [status] to simulate drafts/failures.
Map<String, dynamic> fakePublishRenderJson({
  String id = 'r-20261005120000.mp4',
  String status = 'completed',
  int sizeBytes = 12 * 1024 * 1024,
}) =>
    {
      'id': id,
      'clip_id': 'e-20261005120000',
      'origin': 'editor',
      'created_at': '2026-10-05T12:00:00.000000Z',
      'status': status,
      'elapsed_s': 8.5,
      'output': {
        'path': r'C:\fake\renders\r-20261005120000.mp4',
        'size_bytes': sizeBytes,
      },
      'qc': {'status': 'pass', 'issues': <dynamic>[]},
      'plan': {'reframe_mode': 'auto', 'captions': {'preset': 'clean', 'events': 6}},
    };

/// Phase 8 - an upload job as returned by `jobs.list`.
Map<String, dynamic> fakePublishJobJson({
  String id = 'j-1',
  String status = 'running',
  double progressPct = 42.5,
  String message = 'uploading 0-1048576',
}) =>
    {
      'id': id,
      'type': 'youtube_publish',
      'project_id': 'p1',
      'status': status,
      'progress_pct': progressPct,
      'message': message,
      'cancel_requested': false,
      'error': null,
      'error_code': null,
      'result': const <String, dynamic>{},
      'origin': 'interactive',
      'params': const <String, dynamic>{},
      'priority': 0,
      'attempts': 0,
      'work_s': 0.0,
      'media_s': 0.0,
      'speed_x': null,
      'paused': false,
      'created_at': '2026-10-05T12:05:00.000000Z',
      'finished_at': null,
    };

// ---------------------------------------------------------------- Milestone C

/// `research.providers` + stored-key metadata. Wikipedia needs no key; Exa is
/// unconfigured until a key is saved (the engine never returns key material).
Map<String, dynamic> fakeResearchProvidersJson({bool exaConfigured = false}) => {
      'research': {
        'providers': [
          {
            'name': 'wikipedia',
            'label': 'Wikipedia (MediaWiki API)',
            'homepage': 'https://www.wikipedia.org/',
            'capabilities': ['web_search', 'page_retrieval', 'metadata'],
            'unsupported': ['news_search', 'video_search'],
            'configured': true,
            'requires_key': false,
            'detail': null,
            'usage': {'calls': 0, 'failures': 0},
          },
          {
            'name': 'exa',
            'label': 'Exa',
            'homepage': 'https://exa.ai/',
            'capabilities': ['web_search', 'news_search'],
            'unsupported': [
              'video_search',
              'page_retrieval',
              'metadata'
            ],
            'configured': exaConfigured,
            'requires_key': true,
            'detail': exaConfigured ? null : 'Exa needs an API key.',
            'usage': {'calls': 0, 'failures': 0},
          },
        ],
        'capabilities': {
          'web_search': ['wikipedia', if (exaConfigured) 'exa'],
          'news_search': [if (exaConfigured) 'exa'],
          'video_search': <dynamic>[],
          'page_retrieval': ['wikipedia'],
          'metadata': ['wikipedia'],
        },
        'usable': ['wikipedia', if (exaConfigured) 'exa'],
        'offline_safe': true,
      },
      'keys': {
        'exa': {
          'configured': exaConfigured,
          'stored_at': exaConfigured ? '2026-11-06T00:00:00Z' : null,
          'hint': exaConfigured ? '…5678' : null,
        }
      },
    };

/// `research.search` job. Completed by default so the UI settles immediately.
Map<String, dynamic> fakeResearchJobJson({String status = 'completed'}) => {
      'id': 'j-research-1',
      'type': 'research_search',
      'project_id': 'p1',
      'category': 'research',
      'status': status,
      'progress_pct': 100.0,
      'message': '1 result(s)',
      'cancel_requested': false,
      'error': null,
      'error_code': null,
      'result': const <String, dynamic>{},
      'origin': 'interactive',
      'params': const <String, dynamic>{},
      'priority': 0,
      'attempts': 0,
      'work_s': 0.0,
      'media_s': 0.0,
      'speed_x': null,
      'paused': false,
      'created_at': '2026-11-06T00:00:00.000000Z',
      'finished_at': status == 'completed' ? '2026-11-06T00:00:02.000000Z' : null,
    };

/// A persisted research document. Only records the engine could really store.
Map<String, dynamic> fakeResearchDocJson({bool empty = false}) {
  final sources = empty
      ? <dynamic>[]
      : [
          {
            'id': 's-1',
            'url': 'https://example.com/recycling',
            'title': 'Battery recycling report',
            'publisher': 'Example Institute',
            'author': 'Ada',
            'source_type': 'article',
            'published_at': '2025-06-01T00:00:00Z',
            'retrieved_at': '2026-11-06T00:00:00Z',
            'provider': 'wikipedia',
            'rights_status': 'UNKNOWN',
            'rights_basis': 'No licence was determined from the page.',
            'review_status': 'pending',
            'retrieval_status': 'fetched',
            'retrieved_text': 'Recycling recovers 42 percent of lithium.',
            'provenance': [
              {'via': 'wikipedia', 'query': 'battery recycling'}
            ],
            'metadata': <String, dynamic>{},
          }
        ];
  final evidence = empty
      ? <dynamic>[]
      : [
          {
            'id': 'e-1',
            'claim': '42 percent of lithium is recovered.',
            'quote': 'Recycling recovers 42 percent of lithium.',
            'source_ids': ['s-1'],
            'verification': 'SUPPORTED',
            'confidence': 'medium',
            'quote_verified': true,
            'conflicts': <dynamic>[],
            'origin': 'user',
          }
        ];
  final reports = empty
      ? <dynamic>[]
      : [
          {
            'id': 'rp-1',
            'title': 'Research report: Battery recycling',
            'status': 'draft',
            'generated_by': 'deterministic-template',
            'sections': {
              'sources': sources,
              'claims': evidence,
              'unverified': <dynamic>[],
            },
            'warnings': <dynamic>[],
          }
        ];
  final ideas = empty
      ? <dynamic>[]
      : [
          {
            'id': 'i-1',
            'title': 'Battery recycling explained',
            'angle': 'Explain the gap between claims.',
            'completeness': 'partial',
            'origin': 'generated',
          }
        ];
  final searches = empty
      ? <dynamic>[]
      : [
          {
            'id': 'q-1',
            'query': 'battery recycling',
            'capability': 'web_search',
            'provider': 'wikipedia',
            'providers': ['wikipedia'],
            'status': 'completed',
            'result_count': 1,
            'started_at': '2026-11-06T00:00:00Z',
            'finished_at': '2026-11-06T00:00:02Z',
            'errors': <dynamic>[],
            'results': [
              {
                'provider': 'wikipedia',
                'title': 'Battery recycling',
                'url': 'https://en.wikipedia.org/?curid=42',
                'publisher': 'Wikipedia',
                'author': null,
                'published_at': null,
                'retrieved_at': '2026-11-06T00:00:00Z',
                'content_type': 'article',
                'description': 'A real provider snippet.',
              }
            ],
          }
        ];
  return {
    'project_id': 'p1',
    'schema_version': 2,
    'topics': empty
        ? <dynamic>[]
        : [
            {
              'id': 't-1',
              'title': 'Battery recycling',
              'summary': 'How much lithium is recovered.',
              'status': 'researching',
              'created_at': '2026-11-06T00:00:00Z',
            }
          ],
    'notes': <dynamic>[],
    'sources': sources,
    'evidence': evidence,
    'ideas': ideas,
    'narratives': <dynamic>[],
    'searches': searches,
    'reports': reports,
    'counts': {
      'topics': empty ? 0 : 1,
      'notes': 0,
      'sources': sources.length,
      'evidence': evidence.length,
      'ideas': ideas.length,
      'narratives': 0,
      'searches': searches.length,
      'reports': reports.length,
    },
  };
}
/// Milestone D: a persisted ranking document as the engine returns it.
Map<String, dynamic> fakeRankingSummaryJson({
  String id = 'rk-1',
  String title = 'Battery recycling ranked',
  String stage = 'planned',
  int candidates = 2,
  int order = 2,
}) =>
    {
      'id': id,
      'title': title,
      'format': 'top5',
      'orientation': 'vertical',
      'entry_count': 5,
      'stage': stage,
      'candidates': candidates,
      'order': order,
      'render_id': null,
      'updated_at': '2026-11-07T00:00:00.000000Z',
    };

Map<String, dynamic> fakeRankingDetailJson({
  bool withScript = false,
  bool withPlan = false,
  bool rendered = false,
  bool emptyOrder = false,
}) {
  final candidates = [
    {
      'id': 'c-1',
      'name': 'Lead-acid battery',
      'description': 'The oldest rechargeable battery type.',
      'origin': 'research',
      'verification': 'SUPPORTED',
      'missing_info': <dynamic>[],
      'conflicts': <dynamic>[],
      'source_ids': ['s-1'],
      'evidence_ids': ['e-1'],
      'attributes': <String, dynamic>{},
      'scores': {'cr-overall': 8.0},
      'weighted_score': 8.0,
      'facts': [
        {
          'evidence_id': 'e-1',
          'text': '42 percent of lithium is recovered.',
          'quote': 'Recycling recovers 42 percent of lithium.',
          'quote_verified': true,
          'verification': 'SUPPORTED',
          'label': 'evidence_supported',
          'source_ids': ['s-1'],
        }
      ],
      'discovered_from': {
        'url': 'https://en.wikipedia.org/wiki/Lead-acid_battery'
      },
    },
    {
      'id': 'c-2',
      'name': 'Lithium-ion battery',
      'description': 'A rechargeable battery type.',
      'origin': 'manual',
      'verification': 'UNVERIFIED',
      'missing_info': ['No evidence attached'],
      'conflicts': <dynamic>[],
      'source_ids': <dynamic>[],
      'evidence_ids': <dynamic>[],
      'attributes': <String, dynamic>{},
      'scores': {'cr-overall': 6.0},
      'weighted_score': 6.0,
      'facts': <dynamic>[],
    },
  ];
  final sections = withScript
      ? [
          {
            'id': 'ns-1',
            'kind': 'hook',
            'title': 'Opening hook',
            'narration': 'Which battery chemistry deserves the top spot?',
            'rank': null,
            'candidate_id': null,
            'visual_direction': 'Title card.',
            'duration_s': 4.0,
            'label': 'subjective',
            'facts': <dynamic>[],
            'source_ids': <dynamic>[],
            'edited': false,
          },
          {
            'id': 'ns-2',
            'kind': 'entry',
            'title': '#1 Lead-acid battery',
            'narration': 'Number 1: Lead-acid battery. Verified: 42 percent '
                'of lithium is recovered.',
            'rank': 1,
            'candidate_id': 'c-1',
            'visual_direction': 'Full-frame visual.',
            'duration_s': 8.0,
            'label': 'evidence_supported',
            'facts': [
              {
                'evidence_id': 'e-1',
                'text': '42 percent of lithium is recovered.',
                'quote': 'Recycling recovers 42 percent of lithium.',
                'quote_verified': true,
                'verification': 'SUPPORTED',
                'label': 'evidence_supported',
                'source_ids': ['s-1'],
              }
            ],
            'source_ids': ['s-1'],
            'edited': false,
          },
        ]
      : <dynamic>[];
  final planSegments = withPlan
      ? [
          {
            'id': 'ps001',
            'section_id': 'ns-1',
            'kind': 'hook',
            'rank': null,
            'candidate_id': null,
            'title': 'Opening hook',
            'narration': 'Which battery chemistry deserves the top spot?',
            'duration_s': 4.0,
            'visual_asset_id': 'a-1',
            'visual_path': r'C:\fake\source.mp4',
            'visual_kind': 'imported_media',
            'requires_user_input': false,
            'scene_description': 'Title card.',
            'transition': 'fade',
            'captions': true,
            'attribution': '',
          },
          {
            'id': 'ps002',
            'section_id': 'ns-2',
            'kind': 'entry',
            'rank': 1,
            'candidate_id': 'c-1',
            'title': '#1 Lead-acid battery',
            'narration': 'Number 1: Lead-acid battery.',
            'duration_s': 8.0,
            'visual_asset_id': null,
            'visual_path': null,
            'visual_kind': null,
            'requires_user_input': true,
            'scene_description': 'Full-frame visual.',
            'transition': 'cut',
            'captions': true,
            'attribution': 'Evidence: 1 saved claim(s)',
          },
        ]
      : <dynamic>[];
  return {
    'id': 'rk-1',
    'project_id': 'p1',
    'topic_id': 't-1',
    'title': 'Battery recycling ranked',
    'format': 'top5',
    'orientation': 'vertical',
    'entry_count': 5,
    'stage': rendered ? 'rendered' : (withPlan ? 'planned' : 'ranked'),
    'criteria': [
      {'id': 'cr-overall', 'name': 'Overall', 'weight': 1.0,
        'description': 'Your overall judgment.'}
    ],
    'candidates': candidates,
    'order': emptyOrder ? <dynamic>[] : ['c-1', 'c-2'],
    'positions': emptyOrder
        ? <dynamic>[]
        : [
            {
              'rank': 1,
              'candidate_id': 'c-1',
              'name': 'Lead-acid battery',
              'weighted_score': 8.0,
              'tier': null,
              'explanation': '',
            },
            {
              'rank': 2,
              'candidate_id': 'c-2',
              'name': 'Lithium-ion battery',
              'weighted_score': 6.0,
              'tier': null,
              'explanation': '',
            },
          ],
    'explanations': <String, dynamic>{},
    'tier_labels': <dynamic>[],
    'script': {
      'generated_by': 'deterministic-template',
      'sections': sections,
      'total_duration_s': withScript ? 12.0 : 0.0,
    },
    'plan': {
      'segments': planSegments,
      'total_duration_s': withPlan ? 12.0 : 0.0,
      'narration': {'status': 'not_generated'},
      'captions': {'mode': 'sidecar_srt', 'burned': false},
    },
    'validation': {
      'errors': emptyOrder ? ['Set the ranking order.'] : <dynamic>[],
      'warnings': <dynamic>['Lithium-ion battery has no evidence attached; '
          'its position is a subjective judgment.'],
      'ready_to_render': !emptyOrder,
    },
    'render_id': rendered ? 'rk-render-1' : null,
    'render': rendered
        ? {
            'path': r'C:\fake\workspace\output\p1\rk-render-1.mp4',
            'width': 1080,
            'height': 1920,
            'duration_s': 12.5,
            'size_bytes': 2500000,
            'qc_passed': true,
            'narration_status': 'synthesized',
          }
        : <String, dynamic>{},
    'review': {
      'status': 'pending',
      'revision': 0,
    },
    'counts': {'candidates': 2, 'ranked': 2, 'evidence': 1},
  };
}
