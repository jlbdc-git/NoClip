import 'dart:async';

import 'package:flutter/foundation.dart';

import '../engine/engine_gateway.dart';
import '../engine/launch.dart';
import '../engine/protocol.dart';
import '../models/models.dart';
import '../models/analytics_models.dart';
import '../models/workflow_models.dart';
import '../models/autonomy_models.dart';

/// Central UI state: mirrors the engine's data and translates RPC errors
/// into user-visible messages. Nothing is cached from a previous engine run
/// without being re-fetched.
class AppState extends ChangeNotifier {
  AppState({required this.gateway}) {
    gateway.engineEvents.listen(_onEngineEvent);
    gateway.addListener(_onGatewayChanged);
  }

  final EngineGateway gateway;
  StreamSubscription<EngineEvent>? _eventSub;

  EngineStatus get engineStatus => gateway.status;
  String? get engineError => gateway.lastError;
  List<String> get engineLogs => gateway.recentLogs;

  EngineInfo? engineInfo;
  AppSettings? settings;
  SystemInfo? systemInfo;
  StorageStats? storageStats;
  List<ProjectSummary> projects = [];
  DiagReport? diagnostics;

  // Phase 2 state
  final Map<String, JobInfo> jobs = {};
  final Map<String, ProjectSummary> projectDetails = {};
  final Map<String, Transcript?> transcripts = {};
  List<MediaLibraryItem> mediaLibrary = [];
  SttInfo? sttInfo;

  // Phase 3 state
  final Map<String, ClipsDocument?> clips = {};
  LlmInfo? llmInfo;

  // Phase 4 state
  final Map<String, List<RenderRecord>> renders = {};
  VisionInfo? visionInfo;

  // Phase 5 state (editor + review)
  final Map<String, EditDoc> edits = {};
  final Map<String, ReviewState> reviews = {};
  bool editing = false;

  // Phase 6 state (persistent batch queue)
  List<JobInfo> queueJobs = [];
  QueueStats? queueStats;
  bool queuePaused = false;
  String? queueRunningId;
  String queueDbPath = '';
  bool loadingQueue = false;

  // Phase 7 state (campaigns + compliance)
  List<Campaign> campaigns = [];
  final Map<String, ComplianceReport> compliance = {};
  bool loadingCampaigns = false;
  bool runningCompliance = false;

  bool initializing = false;
  bool _sawEngineReady = false;
  bool savingSettings = false;
  bool creatingProject = false;
  bool runningDiagnostics = false;
  bool refreshingSystem = false;
  bool importingMedia = false;
  bool importingProject = false;
  bool loadingProject = false;
  String? lastError;
  String? lastNotice;

  bool get isBusy =>
      initializing || savingSettings || creatingProject || runningDiagnostics;

  void _onGatewayChanged() {
    notifyListeners();
  }

  @override
  void dispose() {
    _eventSub?.cancel();
    gateway.removeListener(_onGatewayChanged);
    super.dispose();
  }

  void _onEngineEvent(EngineEvent event) {
    if (event.name == 'engine.ready') {
      // The FIRST engine.ready is the initial launch; initialize() already
      // loads everything after gateway.start() returns. Only a later ready
      // means the engine crashed and was restarted under us. Reloading on
      // the first one races gateway.start() (the gateway is still
      // `starting` when it emits the event) and every call fails.
      if (!_sawEngineReady) {
        _sawEngineReady = true;
        return;
      }
      unawaited(_reloadAfterRestart());
    } else if (event.name == 'job.update') {
      final job = JobInfo.fromJson(event.data);
      jobs[job.id] = job;
      if (job.isFromQueue) {
        _mergeQueueJob(job);
      }
      notifyListeners();
    } else if (event.name == 'queue.update') {
      // The engine pushes queue-level state (pause flag, counts, throughput)
      // after every dispatch or status change.
      queuePaused = event.data['queue_paused'] == true;
      queueRunningId = event.data['running_id']?.toString();
      final stats = event.data['stats'];
      if (stats is Map<String, dynamic>) {
        queueStats = QueueStats.fromJson(stats);
      }
      notifyListeners();
    } else if (event.name == 'workflow.update') {
      final raw = event.data['workflow'];
      if (raw is Map) {
        final workflow = WorkflowRecord.fromJson(
          Map<String, dynamic>.from(raw),
        );
        final index = workflows.indexWhere((item) => item.id == workflow.id);
        if (index >= 0) {
          workflows[index] = workflow;
        } else if (workflow.id.isNotEmpty) {
          workflows.insert(0, workflow);
        }
        notifyListeners();
      }
    }
  }

  JobInfo? activeJobForProject(String projectId, String type) {
    for (final job in jobs.values) {
      if (job.projectId == projectId && job.type == type && job.isActive) {
        return job;
      }
    }
    return null;
  }

  Future<void> _reloadAfterRestart() async {
    try {
      await reloadEngineInfo();
      await Future.wait([refreshProjects(), refreshStorage(), refreshSystem()]);
      await refreshWorkflows();
    } on RpcError catch (e) {
      setError('Engine restart refresh failed: ${e.message}');
    }
  }

  // ------------------------------------------------------------------ errors
  void setError(String? message) {
    lastError = message;
    if (message != null) {
      debugPrint('AppState error: $message');
    }
    notifyListeners();
  }

  // (see rpc helper at the bottom)

  void setNotice(String? message) {
    lastNotice = message;
    notifyListeners();
  }

  // ----------------------------------------------------------------- startup
  Future<bool> initialize() async {
    if (initializing || engineStatus == EngineStatus.running) return true;
    initializing = true;
    setError(null);
    notifyListeners();
    try {
      await gateway.start();
      await reloadEngineInfo();
      await loadSettings();
      await Future.wait([
        refreshProjects(),
        refreshStorage(),
        refreshSystem(),
        refreshJobs(),
        refreshSttInfo(),
        refreshLlmInfo(),
        refreshVisionInfo(),
        refreshQueue(),
        refreshCampaigns(),
        refreshWorkflows(),
        refreshWorkflowTemplates(),
      ]);
      return true;
    } on EngineLaunchException catch (e) {
      setError(e.toString());
      return false;
    } on RpcError catch (e) {
      setError('Engine error: [${e.code}] ${e.message}');
      return false;
    } catch (e) {
      setError('Unexpected startup failure: $e');
      return false;
    } finally {
      initializing = false;
      notifyListeners();
    }
  }

  Future<void> reloadEngineInfo() async {
    engineInfo = EngineInfo.fromJson(await rpc('engine.info'));
    notifyListeners();
  }

  // ---------------------------------------------------------------- settings
  Future<void> loadSettings() async {
    final payload = await rpc('settings.get');
    settings = AppSettings.fromJson(
      (payload['settings'] as Map<String, dynamic>?) ?? const {},
    );
    notifyListeners();
  }

  Future<bool> saveSettings(AppSettings updated) async {
    savingSettings = true;
    setError(null);
    notifyListeners();
    try {
      final payload = await rpc(
        'settings.update',
        params: {'updates': updated.toUpdateMap()},
      );
      settings = AppSettings.fromJson(
        (payload['settings'] as Map<String, dynamic>?) ?? const {},
      );
      setNotice('Settings saved.');
      return true;
    } on RpcError catch (e) {
      setError('Settings rejected: [${e.code}] ${e.message}');
      return false;
    } finally {
      savingSettings = false;
      notifyListeners();
    }
  }

  // ------------------------------------------------------------ live metrics
  Future<void> refreshSystem() async {
    refreshingSystem = true;
    notifyListeners();
    try {
      systemInfo = SystemInfo.fromJson(await rpc('system.info'));
    } on RpcError catch (e) {
      setError('system.info failed: [${e.code}] ${e.message}');
    } finally {
      refreshingSystem = false;
      notifyListeners();
    }
  }

  Future<void> refreshStorage() async {
    try {
      storageStats = StorageStats.fromJson(await rpc('storage.stats'));
      notifyListeners();
    } on RpcError catch (e) {
      setError('storage.stats failed: [${e.code}] ${e.message}');
    }
  }

  Future<void> openFolder(String dir) async {
    try {
      await rpc('storage.open', params: {'dir': dir});
      setNotice('Opened folder in Explorer.');
    } on RpcError catch (e) {
      setError('Could not open folder: [${e.code}] ${e.message}');
    }
  }

  // ---------------------------------------------------------------- projects
  Future<void> refreshProjects() async {
    try {
      final payload = await rpc('projects.list');
      projects = ((payload['projects'] as List?) ?? const [])
          .whereType<Map>()
          .map((p) => ProjectSummary.fromJson(Map<String, dynamic>.from(p)))
          .toList();
      notifyListeners();
    } on RpcError catch (e) {
      setError('projects.list failed: [${e.code}] ${e.message}');
    }
  }

  // ------------------------------------------------- Phase 2: media + STT
  Future<void> refreshJobs() async {
    try {
      final payload = await rpc('jobs.list');
      // jobs.list only knows interactive jobs. The one-click pipeline runs in
      // the queue, so keep those entries instead of wiping the panel's job.
      final queueJobs = Map<String, JobInfo>.fromEntries(
        jobs.entries.where((entry) => entry.value.isFromQueue),
      );
      jobs
        ..clear()
        ..addEntries(queueJobs.entries)
        ..addEntries(
          ((payload['jobs'] as List?) ?? const [])
              .whereType<Map>()
              .map((j) => JobInfo.fromJson(Map<String, dynamic>.from(j)))
              .map((j) => MapEntry(j.id, j)),
        );
      notifyListeners();
    } on RpcError catch (e) {
      setError('jobs.list failed: [${e.code}] ${e.message}');
    }
  }

  Future<void> refreshSttInfo() async {
    try {
      sttInfo = SttInfo.fromJson(await rpc('stt.info'));
      notifyListeners();
    } on RpcError catch (e) {
      setError('stt.info failed: [${e.code}] ${e.message}');
    }
  }

  Future<ProjectSummary?> loadProject(String projectId) async {
    loadingProject = true;
    notifyListeners();
    try {
      final payload = await rpc('projects.get', params: {'id': projectId});
      final project = ProjectSummary.fromJson(
        (payload['project'] as Map<String, dynamic>?) ?? const {},
      );
      projectDetails[projectId] = project;
      await loadTranscript(projectId);
      return project;
    } on RpcError catch (e) {
      setError('Load project failed: [${e.code}] ${e.message}');
      return null;
    } finally {
      loadingProject = false;
      notifyListeners();
    }
  }

  Future<Transcript?> loadTranscript(String projectId) async {
    try {
      final payload = await rpc(
        'transcript.get',
        params: {'project_id': projectId},
      );
      transcripts[projectId] = Transcript.fromJson(
        (payload['transcript'] as Map<String, dynamic>?) ?? const {},
      );
    } on RpcError catch (e) {
      if (e.code == 'NOT_FOUND') {
        transcripts[projectId] = null;
      } else {
        setError('Load transcript failed: [${e.code}] ${e.message}');
      }
    }
    notifyListeners();
    return transcripts[projectId];
  }

  Future<bool> importMedia(
    String projectId,
    String sourcePath, {
    bool copy = true,
  }) async {
    importingMedia = true;
    setError(null);
    notifyListeners();
    try {
      final payload = await rpc(
        'media.import',
        params: {
          'project_id': projectId,
          'source_path': sourcePath,
          'copy': copy,
        },
      );
      final project = ProjectSummary.fromJson(
        (payload['project'] as Map<String, dynamic>?) ?? const {},
      );
      projectDetails[projectId] = project;
      setNotice('Imported ${project.sourceMedia?.filename ?? "media"}.');
      return true;
    } on RpcError catch (e) {
      setError('Import failed: [${e.code}] ${e.message}');
      return false;
    } finally {
      importingMedia = false;
      notifyListeners();
    }
  }

  Future<bool> startTranscription(
    String projectId, {
    String? model,
    String? language,
  }) async {
    setError(null);
    try {
      await rpc(
        'jobs.start',
        params: {
          'type': 'transcribe',
          'project_id': projectId,
          'options': {
            if (model != null && model.isNotEmpty) 'model': model,
            if (language != null && language.isNotEmpty) 'language': language,
          },
        },
      );
      await refreshJobs();
      return true;
    } on RpcError catch (e) {
      setError('Could not start transcription: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<void> cancelJob(String jobId) async {
    try {
      await rpc('jobs.cancel', params: {'id': jobId});
      await refreshJobs();
    } on RpcError catch (e) {
      setError('Cancel failed: [${e.code}] ${e.message}');
    }
  }

  Future<void> loadMediaLibrary() async {
    try {
      final payload = await rpc('media.library');
      mediaLibrary = ((payload['items'] as List?) ?? const [])
          .whereType<Map>()
          .map((i) => MediaLibraryItem.fromJson(Map<String, dynamic>.from(i)))
          .toList();
      notifyListeners();
    } on RpcError catch (e) {
      setError('Media library failed: [${e.code}] ${e.message}');
    }
  }

  // ------------------------------------------------- Phase 3: clip discovery
  Future<void> refreshLlmInfo() async {
    try {
      llmInfo = LlmInfo.fromJson(await rpc('llm.info'));
      notifyListeners();
    } on RpcError catch (e) {
      setError('llm.info failed: [${e.code}] ${e.message}');
    }
  }

  Future<ClipsDocument?> loadClips(String projectId) async {
    try {
      final payload = await rpc('clips.get', params: {'project_id': projectId});
      clips[projectId] = ClipsDocument.fromJson(
        (payload['clips'] as Map<String, dynamic>?) ?? const {},
      );
    } on RpcError catch (e) {
      if (e.code == 'NOT_FOUND') {
        clips[projectId] = null;
      } else {
        setError('Load clips failed: [${e.code}] ${e.message}');
      }
    }
    notifyListeners();
    return clips[projectId];
  }

  Future<bool> discoverClips(
    String projectId, {
    String? scorer,
    double? overlapTolerance,
    Map<String, double>? weights,
  }) async {
    setError(null);
    try {
      await rpc(
        'jobs.start',
        params: {
          'type': 'discover',
          'project_id': projectId,
          'options': {
            if (scorer != null && scorer.isNotEmpty) 'scorer': scorer,
            'overlap_tolerance': ?overlapTolerance,
            if (weights != null)
              'weights': weights.map((k, v) => MapEntry(k, v)),
          },
        },
      );
      await refreshJobs();
      return true;
    } on RpcError catch (e) {
      setError('Could not start discovery: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> updateClipOverride(
    String projectId,
    String candidateId, {
    bool? selected,
    double? score,
    String? note,
    String? framingStyle,
  }) async {
    try {
      final payload = await rpc(
        'clips.update',
        params: {
          'project_id': projectId,
          'updates': [
            {
              'id': candidateId,
              'selected': ?selected,
              'score': ?score,
              'note': ?note,
              // An empty string clears the per-clip override.
              'framing_style': ?framingStyle,
            },
          ],
        },
      );
      clips[projectId] = ClipsDocument.fromJson(
        (payload['clips'] as Map<String, dynamic>?) ?? const {},
      );
      notifyListeners();
      return true;
    } on RpcError catch (e) {
      setError('Override failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  // ------------------------------------------------- Phase 4: auto editing
  Future<void> refreshVisionInfo() async {
    try {
      visionInfo = VisionInfo.fromJson(await rpc('vision.info'));
      notifyListeners();
    } on RpcError catch (e) {
      setError('vision.info failed: [${e.code}] ${e.message}');
    }
  }

  /// Newest-first renders for a project (empty when nothing has rendered yet).
  Future<List<RenderRecord>> loadRenders(String projectId) async {
    try {
      final payload = await rpc(
        'renders.list',
        params: {'project_id': projectId},
      );
      renders[projectId] = ((payload['renders'] as List?) ?? const [])
          .whereType<Map>()
          .map((r) => RenderRecord.fromJson(Map<String, dynamic>.from(r)))
          .toList();
    } on RpcError catch (e) {
      if (e.code != 'NOT_FOUND') {
        setError('Load renders failed: [${e.code}] ${e.message}');
      }
      renders[projectId] = const [];
    }
    notifyListeners();
    return renders[projectId] ?? const [];
  }

  /// Save a project's framing choice. The engine validates the tokens and
  /// writes them to project.json, so the choice survives a restart and is
  /// what the renderer reads when a clip is rendered later.
  Future<bool> updateProjectFraming(
    String projectId, {
    required String style,
    required String contentPreset,
  }) async {
    setError(null);
    try {
      final payload = await rpc(
        'projects.update',
        params: {
          'id': projectId,
          'updates': {
            'framing': {'style': style, 'content_preset': contentPreset},
          },
        },
      );
      final project = ProjectSummary.fromJson(
        (payload['project'] as Map<String, dynamic>?) ?? const {},
      );
      projectDetails[projectId] = project;
      notifyListeners();
      return true;
    } on RpcError catch (e) {
      setError('Could not save framing: [${e.code}] ${e.message}');
      return false;
    }
  }

  /// Start a 9:16 render for one clip. Returns true if the job was queued.
  /// The engine resolves the clip server-side and verifies the result.
  Future<bool> startRender(
    String projectId,
    String clipId, {
    String captionPreset = 'clean',
    String reframe = 'auto',
    String contentPreset = 'general',
    bool captions = true,
  }) async {
    setError(null);
    try {
      await rpc(
        'render.start',
        params: {
          'project_id': projectId,
          'clip_id': clipId,
          'options': {
            'captions': captions,
            'caption_preset': captionPreset,
            'reframe': reframe,
            'content_preset': contentPreset,
          },
        },
      );
      await refreshJobs();
      return true;
    } on RpcError catch (e) {
      setError('Could not start render: [${e.code}] ${e.message}');
      return false;
    }
  }

  // --------------------------------------------- Phase 5: editor + review
  EditDoc? editFor(String projectId) => edits[projectId];

  ReviewState? reviewFor(String projectId) => reviews[projectId];

  /// Load the EDL for a project. Always succeeds: a project with no edit yet
  /// has a valid empty document rather than an error.
  Future<EditDoc?> loadEdl(String projectId) async {
    try {
      final payload = await rpc('edit.get', params: {'project_id': projectId});
      edits[projectId] = EditDoc.fromJson(
        (payload['edl'] as Map<String, dynamic>?) ?? const {},
      );
    } on RpcError catch (e) {
      if (e.code != 'NOT_FOUND') {
        setError('Load edit failed: [${e.code}] ${e.message}');
        return null;
      }
      edits.remove(projectId);
    }
    notifyListeners();
    return edits[projectId];
  }

  /// Apply edit operations as one undoable step. `operations` is the engine's
  /// own shape: `{'op': 'trim', 'args': {...}}`.
  Future<bool> applyEdl(
    String projectId,
    List<Map<String, dynamic>> operations,
  ) async {
    if (operations.isEmpty) return false;
    editing = true;
    setError(null);
    notifyListeners();
    try {
      final payload = await rpc(
        'edit.apply',
        params: {'project_id': projectId, 'operations': operations},
      );
      edits[projectId] = EditDoc.fromJson(
        (payload['edl'] as Map<String, dynamic>?) ?? const {},
      );
      // An edit invalidates any verdict, so the review state is re-read.
      await loadReview(projectId);
      return true;
    } on RpcError catch (e) {
      setError('Edit failed: [${e.code}] ${e.message}');
      return false;
    } finally {
      editing = false;
      notifyListeners();
    }
  }

  Future<bool> undoEdit(String projectId) async {
    editing = true;
    notifyListeners();
    try {
      final payload = await rpc('edit.undo', params: {'project_id': projectId});
      edits[projectId] = EditDoc.fromJson(
        (payload['edl'] as Map<String, dynamic>?) ?? const {},
      );
      await loadReview(projectId);
      return true;
    } on RpcError catch (e) {
      setError('Undo failed: [${e.code}] ${e.message}');
      return false;
    } finally {
      editing = false;
      notifyListeners();
    }
  }

  Future<bool> redoEdit(String projectId) async {
    editing = true;
    notifyListeners();
    try {
      final payload = await rpc('edit.redo', params: {'project_id': projectId});
      edits[projectId] = EditDoc.fromJson(
        (payload['edl'] as Map<String, dynamic>?) ?? const {},
      );
      await loadReview(projectId);
      return true;
    } on RpcError catch (e) {
      setError('Redo failed: [${e.code}] ${e.message}');
      return false;
    } finally {
      editing = false;
      notifyListeners();
    }
  }

  /// Render every enabled segment and join them into one 9:16 file.
  Future<bool> startEditRender(String projectId) async {
    setError(null);
    try {
      await rpc(
        'edit.render.start',
        params: {'project_id': projectId},
        timeout: const Duration(seconds: 60),
      );
      await refreshJobs();
      return true;
    } on RpcError catch (e) {
      setError('Could not start the edit render: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<ReviewState?> loadReview(String projectId) async {
    try {
      final payload = await rpc(
        'review.get',
        params: {'project_id': projectId},
      );
      reviews[projectId] = ReviewState.fromJson(
        (payload['review'] as Map<String, dynamic>?) ?? const {},
      );
    } on RpcError catch (e) {
      if (e.code != 'NOT_FOUND') {
        setError('Load review failed: [${e.code}] ${e.message}');
        return null;
      }
      reviews.remove(projectId);
    }
    notifyListeners();
    return reviews[projectId];
  }

  /// Record a review verdict. `decision` is approved / rejected / sent_back.
  Future<bool> decideReview(
    String projectId, {
    required String decision,
    required String reviewer,
    String note = '',
  }) async {
    editing = true;
    setError(null);
    notifyListeners();
    try {
      final payload = await rpc(
        'review.decide',
        params: {
          'project_id': projectId,
          'decision': decision,
          'reviewer': reviewer,
          'note': note,
        },
      );
      edits[projectId] = EditDoc.fromJson(
        (payload['edl'] as Map<String, dynamic>?) ?? const {},
      );
      await loadReview(projectId);
      setNotice('Review recorded: $decision');
      return true;
    } on RpcError catch (e) {
      setError('Review failed: [${e.code}] ${e.message}');
      return false;
    } finally {
      editing = false;
      notifyListeners();
    }
  }

  /// A real preview frame, extracted by FFmpeg from a rendered file.
  Future<MediaThumbnail?> loadThumbnail(
    String videoPath, {
    double atS = 0,
    int width = 540,
  }) async {
    try {
      final payload = await rpc(
        'media.thumbnail',
        params: {'path': videoPath, 'at_s': atS, 'width': width},
        timeout: const Duration(seconds: 90),
      );
      return MediaThumbnail.fromJson(
        (payload['thumbnail'] as Map<String, dynamic>?) ?? const {},
      );
    } on RpcError catch (e) {
      setError('Preview unavailable: [${e.code}] ${e.message}');
      return null;
    }
  }

  // --------------------------------------------- Phase 6: batch processing
  /// Insert or update one queue job from a `job.update` event, keeping the
  /// engine's order (running first, then pending in run order, then newest
  /// finished) so the list does not jump around while work happens.
  void _mergeQueueJob(JobInfo job) {
    final existing = queueJobs.indexWhere((j) => j.id == job.id);
    if (existing >= 0) {
      queueJobs[existing] = job;
    } else {
      queueJobs.insert(0, job);
    }
    queueJobs.sort(_compareQueueJobs);
  }

  static int _compareQueueJobs(JobInfo a, JobInfo b) {
    int rank(JobInfo job) {
      if (job.status == 'running') return 0;
      if (job.isPending) return 1;
      return 2;
    }

    final byRank = rank(a).compareTo(rank(b));
    if (byRank != 0) return byRank;
    if (rank(a) == 1) return a.priority.compareTo(b.priority);
    return (b.finishedAtFallback).compareTo(a.finishedAtFallback);
  }

  /// The whole queue plus its measured throughput.
  Future<QueueOverview?> refreshQueue() async {
    loadingQueue = true;
    notifyListeners();
    try {
      final payload = await rpc('queue.list');
      final overview = QueueOverview.fromJson(payload);
      queueJobs = overview.jobs..sort(_compareQueueJobs);
      // Mirror queue rows into the job map so a page that watches
      // `jobs[id]` (the one-click panel) still converges when an event was
      // missed: the engine's row is the authority.
      for (final job in overview.jobs) {
        jobs[job.id] = job;
      }
      queuePaused = overview.queuePaused;
      queueRunningId = overview.runningId;
      queueDbPath = overview.dbPath;
      queueStats = overview.stats;
      return overview;
    } on RpcError catch (e) {
      setError('queue.list failed: [${e.code}] ${e.message}');
      return null;
    } finally {
      loadingQueue = false;
      notifyListeners();
    }
  }

  /// Queue throughput together with a fresh reading of the machine.
  Future<void> refreshQueueStats() async {
    try {
      final payload = await rpc(
        'queue.stats',
        timeout: const Duration(seconds: 60),
      );
      final stats = payload['stats'];
      if (stats is Map<String, dynamic>) {
        queueStats = QueueStats.fromJson(stats);
      }
      queuePaused = payload['queue_paused'] == true;
      queueRunningId = payload['running_id']?.toString();
      systemInfo = SystemInfo.fromJson(
        (payload['system'] as Map<String, dynamic>?) ?? const {},
      );
      notifyListeners();
    } on RpcError catch (e) {
      setError('queue.stats failed: [${e.code}] ${e.message}');
    }
  }

  /// Add one or many units of work. Returns true when the engine accepted
  /// them; the engine validates project/clip when the job is dispatched, so a
  /// bad entry fails alone instead of blocking the rest of the batch.
  Future<bool> enqueueQueue(List<QueueRequest> requests) async {
    if (requests.isEmpty) return false;
    setError(null);
    try {
      await rpc(
        'queue.enqueue',
        params: {'items': requests.map((r) => r.toJson()).toList()},
      );
      await refreshQueue();
      setNotice('Queued ${requests.length} job(s).');
      return true;
    } on RpcError catch (e) {
      setError('Could not queue the batch: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> pauseQueueJob(String jobId) =>
      _queueAction('queue.pause', jobId, 'Pause');

  Future<bool> resumeQueueJob(String jobId) =>
      _queueAction('queue.resume', jobId, 'Resume');

  Future<bool> cancelQueueJob(String jobId) =>
      _queueAction('queue.cancel', jobId, 'Cancel');

  Future<bool> retryQueueJob(String jobId) =>
      _queueAction('queue.retry', jobId, 'Retry');

  Future<bool> _queueAction(String method, String jobId, String verb) async {
    setError(null);
    try {
      await rpc(method, params: {'id': jobId});
      await refreshQueue();
      return true;
    } on RpcError catch (e) {
      setError('$verb failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  /// Move a pending job to `position` (0 = next to run).
  Future<bool> reorderQueueJob(String jobId, int position) async {
    setError(null);
    try {
      await rpc('queue.reorder', params: {'id': jobId, 'position': position});
      await refreshQueue();
      return true;
    } on RpcError catch (e) {
      setError('Reorder failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  /// Pause or resume dispatch of the whole queue. A job that is already
  /// running is left to finish.
  Future<bool> setQueuePaused(bool paused) async {
    setError(null);
    try {
      await rpc('queue.set_paused', params: {'paused': paused});
      queuePaused = paused;
      await refreshQueue();
      return true;
    } on RpcError catch (e) {
      setError('Could not change the queue state: [${e.code}] ${e.message}');
      return false;
    }
  }

  /// Delete finished jobs. Pending and running jobs are never removed.
  Future<bool> clearFinishedQueueJobs() async {
    setError(null);
    try {
      final payload = await rpc('queue.clear');
      final removed = (payload['removed'] as num?)?.toInt() ?? 0;
      await refreshQueue();
      setNotice('Removed $removed finished job(s).');
      return true;
    } on RpcError catch (e) {
      setError('Clear failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  // ------------------------------------------------ Phase 7: campaigns
  Future<void> refreshCampaigns() async {
    loadingCampaigns = true;
    notifyListeners();
    try {
      final payload = await rpc('campaign.list');
      campaigns = ((payload['campaigns'] as List?) ?? const [])
          .whereType<Map>()
          .map((c) => Campaign.fromJson(Map<String, dynamic>.from(c)))
          .toList();
    } on RpcError catch (e) {
      setError('campaign.list failed: [${e.code}] ${e.message}');
    } finally {
      loadingCampaigns = false;
      notifyListeners();
    }
  }

  /// Create a campaign from the add-sheet form values. Returns the error
  /// message on rejection (validation happens engine-side).
  Future<String?> createCampaign(Map<String, dynamic> fields) async {
    setError(null);
    try {
      await rpc('campaign.create', params: fields);
      await refreshCampaigns();
      setNotice('Campaign created.');
      return null;
    } on RpcError catch (e) {
      return '[${e.code}] ${e.message}';
    }
  }

  Future<String?> updateCampaign(
    String id,
    Map<String, dynamic> updates,
  ) async {
    setError(null);
    try {
      await rpc('campaign.update', params: {'id': id, 'updates': updates});
      await refreshCampaigns();
      setNotice('Campaign updated.');
      return null;
    } on RpcError catch (e) {
      return '[${e.code}] ${e.message}';
    }
  }

  Future<bool> deleteCampaign(String id) async {
    setError(null);
    try {
      await rpc('campaign.delete', params: {'id': id});
      await refreshCampaigns();
      setNotice('Campaign deleted.');
      return true;
    } on RpcError catch (e) {
      setError('Delete failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> attachProjectToCampaign(
    String campaignId,
    String projectId,
  ) async {
    setError(null);
    try {
      await rpc(
        'campaign.attach',
        params: {'id': campaignId, 'project_id': projectId},
      );
      await Future.wait([refreshCampaigns(), refreshProjects()]);
      return true;
    } on RpcError catch (e) {
      setError('Attach failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> detachProjectFromCampaign(
    String campaignId,
    String projectId,
  ) async {
    setError(null);
    try {
      await rpc(
        'campaign.detach',
        params: {'id': campaignId, 'project_id': projectId},
      );
      await Future.wait([refreshCampaigns(), refreshProjects()]);
      return true;
    } on RpcError catch (e) {
      setError('Detach failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  /// The stored compliance report for a project (may be not_evaluated).
  ComplianceReport? complianceFor(String projectId) => compliance[projectId];

  Future<ComplianceReport?> loadCompliance(String projectId) async {
    try {
      final payload = await rpc(
        'compliance.get',
        params: {'project_id': projectId},
      );
      compliance[projectId] = ComplianceReport.fromJson(
        (payload['compliance'] as Map<String, dynamic>?) ?? const {},
      );
    } on RpcError catch (e) {
      setError('compliance.get failed: [${e.code}] ${e.message}');
      return null;
    }
    notifyListeners();
    return compliance[projectId];
  }

  /// Run the checks now. Returns the fresh report, or null on failure.
  Future<ComplianceReport?> runCompliance(String projectId) async {
    runningCompliance = true;
    setError(null);
    notifyListeners();
    try {
      final payload = await rpc(
        'compliance.run',
        params: {'project_id': projectId},
        timeout: const Duration(seconds: 120),
      );
      final report = ComplianceReport.fromJson(
        (payload['compliance'] as Map<String, dynamic>?) ?? const {},
      );
      compliance[projectId] = report;
      return report;
    } on RpcError catch (e) {
      setError('Compliance check failed: [${e.code}] ${e.message}');
      return null;
    } finally {
      runningCompliance = false;
      notifyListeners();
    }
  }

  /// Record a human override. Returns the error message, or null on success.
  Future<String?> overrideCompliance(
    String projectId, {
    required String decision,
    required String author,
    required String reason,
  }) async {
    setError(null);
    try {
      final payload = await rpc(
        'compliance.override',
        params: {
          'project_id': projectId,
          'decision': decision,
          'author': author,
          'reason': reason,
        },
      );
      compliance[projectId] = ComplianceReport.fromJson(
        (payload['compliance'] as Map<String, dynamic>?) ?? const {},
      );
      setNotice('Override recorded.');
      return null;
    } on RpcError catch (e) {
      return '[${e.code}] ${e.message}';
    }
  }

  // ------------------------------------------------ Phase 7 end

  Future<bool> createProject(String name) async {
    creatingProject = true;
    setError(null);
    notifyListeners();
    try {
      await rpc('projects.create', params: {'name': name});
      await refreshProjects();
      setNotice('Project created: $name');
      return true;
    } on RpcError catch (e) {
      setError('Create failed: [${e.code}] ${e.message}');
      return false;
    } finally {
      creatingProject = false;
      notifyListeners();
    }
  }

  /// Hide a project from the active list. Files are untouched, and the
  /// project can be restored to exactly the state it had.
  Future<bool> archiveProject(ProjectSummary project) async {
    try {
      await rpc('projects.archive', params: {'id': project.id});
      await refreshProjects();
      setNotice('Archived "${project.name}". Its files are still on disk.');
      return true;
    } on RpcError catch (e) {
      setError('Archive failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> restoreProject(ProjectSummary project) async {
    try {
      await rpc('projects.restore', params: {'id': project.id});
      await refreshProjects();
      setNotice('Restored "${project.name}".');
      return true;
    } on RpcError catch (e) {
      setError('Restore failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  /// Where a project lives on disk (path + size), for "show in folder".
  Future<ProjectLocation?> locateProject(ProjectSummary project) async {
    try {
      final payload = await rpc('projects.locate', params: {'id': project.id});
      return ProjectLocation.fromJson(
        (payload as Map<String, dynamic>?) ?? const {},
      );
    } on RpcError catch (e) {
      setError('Could not locate the project: [${e.code}] ${e.message}');
      return null;
    }
  }

  /// Open the project folder in Explorer (the engine validates the path).
  Future<bool> revealProject(ProjectSummary project) async {
    try {
      await rpc('projects.reveal', params: {'id': project.id});
      return true;
    } on RpcError catch (e) {
      setError('Could not open the folder: [${e.code}] ${e.message}');
      return false;
    }
  }

  /// Write a restorable backup zip to [destination] (a folder).
  Future<String?> exportProject(
    ProjectSummary project,
    String destination,
  ) async {
    try {
      final payload = await rpc(
        'projects.export',
        params: {'id': project.id, 'destination': destination},
        timeout: const Duration(minutes: 10),
      );
      final path = (payload as Map<String, dynamic>?)?['path']?.toString();
      setNotice('Backed up "${project.name}" to ${path ?? destination}.');
      return path;
    } on RpcError catch (e) {
      setError('Backup failed: [${e.code}] ${e.message}');
      return null;
    }
  }

  /// Restore a NoClip project backup. The engine validates, stages and
  /// commits the archive; an existing project is never overwritten.
  Future<String?> importProject(String archivePath) async {
    if (importingProject) return 'A project import is already running.';
    importingProject = true;
    setError(null);
    notifyListeners();
    try {
      final payload = await rpc(
        'projects.import',
        params: {'path': archivePath},
        timeout: const Duration(minutes: 15),
      );
      final project = ProjectSummary.fromJson(
        (payload['project'] as Map<String, dynamic>?) ?? const {},
      );
      await refreshProjects();
      setNotice('Restored "${project.name}" from the backup.');
      return project.name;
    } on RpcError catch (e) {
      setError('Restore failed: [${e.code}] ${e.message}');
      return null;
    } finally {
      importingProject = false;
      notifyListeners();
    }
  }

  Future<bool> deleteProject(ProjectSummary project) async {
    try {
      await rpc('projects.delete', params: {'id': project.id});
      await refreshProjects();
      setNotice('Deleted "${project.name}" and all of its files.');
      return true;
    } on RpcError catch (e) {
      setError('Delete failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  // ------------------------------------------------------------- diagnostics
  Future<void> runDiagnostics() async {
    runningDiagnostics = true;
    setError(null);
    notifyListeners();
    try {
      final payload = await rpc(
        'diag.run',
        timeout: const Duration(seconds: 120),
      );
      diagnostics = DiagReport.fromJson(payload);
    } on RpcError catch (e) {
      setError('Diagnostics failed: [${e.code}] ${e.message}');
    } finally {
      runningDiagnostics = false;
      notifyListeners();
    }
  }

  Future<void> runSingleCheck(String name) async {
    try {
      final payload = await rpc(
        'diag.run',
        params: {
          'names': [name],
        },
        timeout: const Duration(seconds: 60),
      );
      final report = DiagReport.fromJson(payload);
      final existing = diagnostics?.checks ?? <DiagCheck>[];
      final merged = existing
          .where((c) => c.name != name)
          .followedBy(report.checks)
          .toList();
      diagnostics = DiagReport(
        checks: merged,
        summary: report.summary,
        ranAt: report.ranAt,
      );
      notifyListeners();
    } on RpcError catch (e) {
      setError('Check "$name" failed: [${e.code}] ${e.message}');
    }
  }

  // ------------------------------------------------------------ engine cycle
  Future<void> restartEngine() async {
    try {
      await gateway.restart();
      await reloadEngineInfo();
      await loadSettings();
      await Future.wait([refreshProjects(), refreshStorage()]);
      setNotice('Engine restarted.');
    } on EngineLaunchException catch (e) {
      setError(e.toString());
    } on RpcError catch (e) {
      setError('Restart failed: [${e.code}] ${e.message}');
    }
  }

  // -------------------------------------------------------------------- rpc
  Future<Map<String, dynamic>> rpc(
    String method, {
    Map<String, dynamic>? params,
    Duration timeout = const Duration(seconds: 45),
  }) {
    return gateway.call(method, params: params, timeout: timeout);
  }

  // ------------------------------------------------------------------ Phase 8
  /// The last known YouTube connect status (null until first refresh).
  YouTubeStatus? youTubeStatus;

  /// True while an OAuth connect flow is waiting for the browser redirect.
  bool connectingYouTube = false;

  /// Newest-first completed renders for the Publishing page's render picker.
  final Map<String, List<RenderRecord>> publishRenders = {};

  /// Job ids started from this page, mapped by project for quick lookup.
  YouTubeStatus get youTubeStatusOrNone {
    final current = youTubeStatus;
    if (current != null) return current;
    final fresh = YouTubeStatus(status: 'none', scope: '', detail: '');
    youTubeStatus = fresh;
    return fresh;
  }

  /// Refresh the connection status. Only a real engine-side token refresh
  /// can report `connected`.
  Future<YouTubeStatus?> refreshYouTubeStatus() async {
    try {
      final payload = await rpc('youtube.status');
      youTubeStatus = YouTubeStatus.fromJson(
        (payload as Map<String, dynamic>?) ?? const {},
      );
    } on RpcError catch (e) {
      setError('youtube.status failed: [${e.code}] ${e.message}');
      return null;
    }
    notifyListeners();
    return youTubeStatus;
  }

  /// Store the app's own Google OAuth client in the engine's DPAPI vault.
  ///
  /// NoClip ships without a client secret: the user registers their own
  /// "Desktop app" client. The values go straight to the encrypted vault and
  /// are never written to source, settings.json or the project tree.
  Future<String?> setYouTubeClient(String clientId, String clientSecret) async {
    setError(null);
    try {
      final payload = await rpc(
        'youtube.client.set',
        params: {
          'client_id': clientId.trim(),
          'client_secret': clientSecret.trim(),
        },
      );
      final map = (payload as Map<String, dynamic>?) ?? const {};
      final dropped = map['grant_dropped'] == true;
      await refreshYouTubeStatus();
      setNotice(
        dropped
            ? 'Client saved. The previous grant belonged to another client, so '
                  'connect again.'
            : 'Client saved. You can connect your channel now.',
      );
      return null;
    } on RpcError catch (e) {
      final message = '[${e.code}] ${e.message}';
      setError('Could not save the YouTube client: $message');
      return message;
    }
  }

  /// Start the OAuth connect flow. The engine binds a loopback port, prints
  /// the consent URL on its automation channel (the app opens it), and the
  /// browser redirect completes the exchange. Long: waits for the user.
  Future<String?> connectYouTube({int? port}) async {
    if (connectingYouTube) return 'Already connecting.';
    connectingYouTube = true;
    setError(null);
    setNotice('Waiting for Google sign-in in your browser…');
    try {
      final payload = await rpc(
        'youtube.connect.start',
        params: port == null ? const {} : {'port': port},
        timeout: const Duration(minutes: 6),
      );
      youTubeStatus = YouTubeStatus.fromJson(
        (payload as Map<String, dynamic>?) ?? const {},
      );
      if (youTubeStatus!.connected) {
        setNotice('YouTube connected.');
      }
      return null;
    } on RpcError catch (e) {
      final message = '[${e.code}] ${e.message}';
      setError('Connect failed: $message');
      return message;
    } finally {
      connectingYouTube = false;
      notifyListeners();
    }
  }

  /// Disconnect: deletes the DPAPI-protected grant. Idempotent.
  Future<String?> disconnectYouTube() async {
    try {
      await rpc('youtube.disconnect');
      youTubeStatus = YouTubeStatus(
        status: 'none',
        scope: '',
        detail: 'Disconnected.',
      );
      setNotice('Disconnected. The stored grant was deleted.');
      return null;
    } on RpcError catch (e) {
      return '[${e.code}] ${e.message}';
    } finally {
      notifyListeners();
    }
  }

  /// Load the completed renders shown in the publish picker (newest-first).
  Future<List<RenderRecord>> loadPublishRenders(String projectId) async {
    try {
      final payload = await rpc(
        'renders.list',
        params: {'project_id': projectId},
      );
      publishRenders[projectId] = ((payload['renders'] as List?) ?? const [])
          .whereType<Map>()
          .map((r) => RenderRecord.fromJson(Map<String, dynamic>.from(r)))
          .where((r) => r.completed)
          .toList();
    } on RpcError catch (e) {
      if (e.code != 'NOT_FOUND') {
        setError('Load renders failed: [${e.code}] ${e.message}');
      }
      publishRenders[projectId] = const [];
    }
    notifyListeners();
    return publishRenders[projectId] ?? const [];
  }

  /// Queue one publish job. Returns the error message, or null on success.
  Future<String?> publishToYouTube(
    String projectId, {
    required String renderId,
    required Map<String, dynamic> metadata,
    String? thumbnailAssetId,
    bool confirmUnapproved = false,
  }) async {
    setError(null);
    try {
      await rpc(
        'publish.start',
        params: {
          'project_id': projectId,
          'render_id': renderId,
          'metadata': metadata,
          'thumbnail_asset_id': ?thumbnailAssetId,
          if (confirmUnapproved) 'confirm_unapproved': true,
        },
        timeout: const Duration(seconds: 60),
      );
      setNotice('Publish job queued.');
      await loadPublications(projectId);
      return null;
    } on RpcError catch (e) {
      return '[${e.code}] ${e.message}';
    }
  }

  /// The durable publication ledger for one project, newest first.
  final Map<String, List<PublicationRecord>> publications = {};

  Future<List<PublicationRecord>> loadPublications(String projectId) async {
    try {
      final payload = await rpc(
        'publish.list',
        params: {'project_id': projectId},
      );
      publications[projectId] = ((payload['items'] as List?) ?? const [])
          .whereType<Map>()
          .map((p) => PublicationRecord.fromJson(Map<String, dynamic>.from(p)))
          .toList();
    } on RpcError catch (e) {
      if (e.code != 'NOT_FOUND') {
        setError('Publications failed: [${e.code}] ${e.message}');
      }
      publications[projectId] = const [];
    }
    notifyListeners();
    return publications[projectId] ?? const [];
  }

  /// Retry a failed/interrupted upload. The engine reconciles the previous
  /// session first, so this can never duplicate an accepted video.
  Future<String?> retryPublication(
    String projectId,
    PublicationRecord record,
  ) async {
    try {
      await rpc(
        'publish.retry',
        params: {'project_id': projectId, 'publication_id': record.id},
        timeout: const Duration(seconds: 60),
      );
      setNotice('Retry started.');
      await loadPublications(projectId);
      return null;
    } on RpcError catch (e) {
      await loadPublications(projectId);
      return '[${e.code}] ${e.message}';
    }
  }

  Future<String?> cancelPublication(
    String projectId,
    PublicationRecord record,
  ) async {
    try {
      await rpc(
        'publish.cancel',
        params: {'project_id': projectId, 'publication_id': record.id},
      );
      setNotice('Publication cancelled locally.');
      await loadPublications(projectId);
      return null;
    } on RpcError catch (e) {
      return '[${e.code}] ${e.message}';
    }
  }

  /// Re-check YouTube processing / schedule state.
  Future<String?> pollPublication(
    String projectId,
    PublicationRecord record,
  ) async {
    try {
      await rpc(
        'publish.poll',
        params: {
          'project_id': projectId,
          'publication_id': record.id,
          'timeout_s': 20,
        },
        timeout: const Duration(seconds: 45),
      );
      await loadPublications(projectId);
      return null;
    } on RpcError catch (e) {
      return '[${e.code}] ${e.message}';
    }
  }

  /// Upload/retry only the thumbnail (the video is untouched).
  Future<String?> retryThumbnail(
    String projectId,
    PublicationRecord record, {
    String? assetId,
  }) async {
    try {
      await rpc(
        'publish.thumbnail',
        params: {
          'project_id': projectId,
          'publication_id': record.id,
          'asset_id': ?assetId,
        },
        timeout: const Duration(seconds: 60),
      );
      setNotice('Thumbnail uploaded.');
      await loadPublications(projectId);
      return null;
    } on RpcError catch (e) {
      await loadPublications(projectId);
      return '[${e.code}] ${e.message}';
    }
  }

  /// Dry-run metadata/approval validation before any upload.
  Future<Map<String, dynamic>?> validatePublication(
    String projectId, {
    required String renderId,
    required Map<String, dynamic> metadata,
    String? thumbnailAssetId,
  }) async {
    try {
      return await rpc(
        'publish.validate',
        params: {
          'project_id': projectId,
          'render_id': renderId,
          'metadata': metadata,
          'thumbnail_asset_id': ?thumbnailAssetId,
        },
      );
    } on RpcError catch (e) {
      setError('Validation failed: [${e.code}] ${e.message}');
      return null;
    }
  }
  // --------------------------------------------------------------- Phase 8 end

  // =============================================================== Phase 9 ==
  // Automatic posting. The engine ships OFF; every method here just talks
  // to autopost.* RPCs. `full` mode requires the engine-side confirmation,
  // which this UI only sends after an explicit dialog.

  AutopostStatus? autopost;
  bool loadingAutopost = false;

  Future<void> refreshAutopost() async {
    loadingAutopost = true;
    notifyListeners();
    try {
      final payload = await rpc(
        'autopost.status',
        timeout: const Duration(seconds: 30),
      );
      final body = (payload as Map)['autopost'];
      if (body is Map) {
        autopost = AutopostStatus.fromJson(Map<String, dynamic>.from(body));
      }
    } on RpcError catch (e) {
      setError('Autopost status failed: [${e.code}] ${e.message}');
    } finally {
      loadingAutopost = false;
      notifyListeners();
    }
  }

  /// Returns the error message, or null on success.
  Future<String?> configureAutopost(Map<String, dynamic> updates) async {
    setError(null);
    try {
      final payload = await rpc(
        'autopost.configure',
        params: {'updates': updates},
        timeout: const Duration(seconds: 30),
      );
      final body = (payload as Map)['autopost'];
      if (body is Map) {
        autopost = AutopostStatus.fromJson(Map<String, dynamic>.from(body));
      }
      notifyListeners();
      return null;
    } on RpcError catch (e) {
      return '[${e.code}] ${e.message}';
    }
  }

  /// Enroll one project/render for automatic posting. `metadata` uses the
  /// same shape the manual publish dialog builds (title required).
  Future<String?> enrollAutopost(
    String projectId, {
    required String renderId,
    required Map<String, dynamic> metadata,
  }) async {
    setError(null);
    try {
      await rpc(
        'autopost.enroll',
        params: {
          'project_id': projectId,
          'render_id': renderId,
          'metadata': metadata,
        },
        timeout: const Duration(seconds: 30),
      );
      setNotice('Enrolled for automatic posting.');
      await refreshAutopost();
      return null;
    } on RpcError catch (e) {
      return '[${e.code}] ${e.message}';
    }
  }

  Future<String?> unenrollAutopost(String projectId) async {
    setError(null);
    try {
      await rpc(
        'autopost.unenroll',
        params: {'project_id': projectId},
        timeout: const Duration(seconds: 30),
      );
      setNotice('Removed from automatic posting.');
      await refreshAutopost();
      return null;
    } on RpcError catch (e) {
      return '[${e.code}] ${e.message}';
    }
  }

  /// One auto-posting pass (what happens depends on the engine-side mode).
  Future<String?> runAutopost() async {
    setError(null);
    try {
      final payload = await rpc(
        'autopost.run',
        timeout: const Duration(seconds: 60),
      );
      final body = (payload as Map)['autopost'];
      if (body is Map) {
        autopost = AutopostStatus.fromJson(Map<String, dynamic>.from(body));
      }
      final started = (payload['started'] as num?)?.toInt() ?? 0;
      setNotice(
        started > 0 ? 'Automatic posting queued $started upload(s).' : 'Automatic posting pass complete — nothing eligible was published.',
      );
      notifyListeners();
      return null;
    } on RpcError catch (e) {
      return '[${e.code}] ${e.message}';
    }
  }

  /// Semi-automatic mode: confirm ONE candidate for this run. The engine
  /// still enforces every other interlock.
  Future<String?> confirmAutopost(String projectId) async {
    setError(null);
    try {
      await rpc(
        'autopost.confirm',
        params: {'project_id': projectId},
        timeout: const Duration(seconds: 60),
      );
      setNotice('Confirmed — publish queued.');
      await refreshAutopost();
      return null;
    } on RpcError catch (e) {
      return '[${e.code}] ${e.message}';
    }
  }
  // --------------------------------------------------------------- Phase 9 end

  // ================================================================= Phase 10 ==
  // Local analytics. Read-only: derived metrics over the existing stores,
  // computed by the engine on demand (never cached client-side).

  AnalyticsReport? analyticsReport;
  bool loadingAnalytics = false;
  CreatorDashboard? creatorDashboard;
  Map<String, dynamic>? creatorAnalyticsStatus;
  String? creatorAnalyticsError;
  bool loadingCreatorDashboard = false;
  int analyticsPeriodDays = 28;
  String? analyticsCustomStart;
  String? analyticsCustomEnd;
  RetentionSnapshot? analyticsRetention;
  bool loadingAnalyticsRetention = false;

  Future<void> refreshAnalytics() async {
    loadingAnalytics = true;
    notifyListeners();
    try {
      final payload = await rpc(
        'analytics.get',
        timeout: const Duration(seconds: 30),
      );
      final body = (payload as Map)['analytics'];
      if (body is Map) {
        analyticsReport = AnalyticsReport.fromJson(
          Map<String, dynamic>.from(body),
        );
      }
      final creator = (payload as Map)['creator_status'];
      if (creator is Map) {
        creatorAnalyticsStatus = Map<String, dynamic>.from(creator);
      }
    } on RpcError catch (e) {
      setError('Analytics failed: [${e.code}] ${e.message}');
    } finally {
      loadingAnalytics = false;
      notifyListeners();
    }
  }

  /// Loads real YouTube analytics. A missing dashboard is an honest empty /
  /// permission state, not a fabricated one.
  Future<void> refreshCreatorDashboard({
    int? days,
    String? start,
    String? end,
  }) async {
    loadingCreatorDashboard = true;
    creatorAnalyticsError = null;
    notifyListeners();
    try {
      final payload = await rpc(
        'analytics.dashboard',
        params: {
          'days': days ?? analyticsPeriodDays,
          if (start != null && start.isNotEmpty) 'start': start,
          if (end != null && end.isNotEmpty) 'end': end,
        },
        timeout: const Duration(seconds: 60),
      );
      final body = (payload as Map)['dashboard'];
      if (body is Map) {
        creatorDashboard = CreatorDashboard.fromJson(
          Map<String, dynamic>.from(body),
        );
        final sync = creatorDashboard?.sync;
        if (sync != null && sync.isNotEmpty) {
          creatorAnalyticsStatus = {...?creatorAnalyticsStatus, 'sync': sync};
        }
      }
    } on RpcError catch (e) {
      creatorAnalyticsError = '[${e.code}] ${e.message}';
    } finally {
      loadingCreatorDashboard = false;
      notifyListeners();
    }
  }

  Future<void> refreshCreatorAnalyticsStatus() async {
    try {
      final payload = await rpc(
        'analytics.sync.status',
        timeout: const Duration(seconds: 30),
      );
      creatorAnalyticsStatus = Map<String, dynamic>.from(payload);
      notifyListeners();
    } on RpcError catch (e) {
      creatorAnalyticsError = '[${e.code}] ${e.message}';
      notifyListeners();
    }
  }

  Future<Map<String, dynamic>?> startCreatorAnalyticsSync() async {
    try {
      final payload = await rpc(
        'analytics.sync.start',
        timeout: const Duration(seconds: 30),
      );
      creatorAnalyticsError = null;
      await refreshCreatorAnalyticsStatus();
      notifyListeners();
      return Map<String, dynamic>.from(payload as Map);
    } on RpcError catch (e) {
      creatorAnalyticsError = '[${e.code}] ${e.message}';
      notifyListeners();
      return null;
    }
  }

  Future<void> loadCreatorRetention(String videoId) async {
    if (videoId.isEmpty) return;
    loadingAnalyticsRetention = true;
    notifyListeners();
    try {
      final payload = await rpc(
        'analytics.retention',
        params: {
          'video_id': videoId,
          'days': analyticsPeriodDays > 0 ? analyticsPeriodDays : 28,
          'refresh': true,
        },
        timeout: const Duration(seconds: 60),
      );
      final body = (payload as Map)['retention'];
      if (body is Map) {
        analyticsRetention = RetentionSnapshot.fromJson(
          Map<String, dynamic>.from(body),
        );
      }
    } on RpcError catch (e) {
      creatorAnalyticsError = '[${e.code}] ${e.message}';
    } finally {
      loadingAnalyticsRetention = false;
      notifyListeners();
    }
  }
  // -------------------------------------------------------------- Phase 10 end

  // ---------------------------------------------------- Workflow Automation
  List<WorkflowRecord> workflows = [];
  List<WorkflowTemplate> workflowTemplates = [];
  WorkflowSummary? workflowSummary;
  final Map<String, Map<String, dynamic>> workflowArtifacts = {};
  bool loadingWorkflows = false;
  bool loadingWorkflowTemplates = false;
  bool busyWorkflow = false;

  String _workflowKey(String projectId, String workflowId) =>
      '$projectId:$workflowId';

  Future<void> refreshWorkflows({String projectId = ''}) async {
    loadingWorkflows = true;
    notifyListeners();
    try {
      final payload = await rpc(
        'workflow.list',
        params: {if (projectId.isNotEmpty) 'project_id': projectId},
        timeout: const Duration(seconds: 30),
      );
      workflows = ((payload['workflows'] as List?) ?? const [])
          .whereType<Map>()
          .map(
            (item) => WorkflowRecord.fromJson(Map<String, dynamic>.from(item)),
          )
          .toList();
      await refreshWorkflowSummary();
    } on RpcError catch (e) {
      setError('Workflows failed: [${e.code}] ${e.message}');
    } finally {
      loadingWorkflows = false;
      notifyListeners();
    }
  }

  Future<void> refreshWorkflowSummary() async {
    try {
      final payload = await rpc(
        'workflow.summary',
        timeout: const Duration(seconds: 30),
      );
      workflowSummary = WorkflowSummary.fromJson(payload);
      notifyListeners();
    } on RpcError catch (e) {
      setError('Workflow summary failed: [${e.code}] ${e.message}');
    }
  }

  Future<void> refreshWorkflowTemplates() async {
    loadingWorkflowTemplates = true;
    notifyListeners();
    try {
      final payload = await rpc(
        'workflow.templates.list',
        timeout: const Duration(seconds: 30),
      );
      workflowTemplates = ((payload['templates'] as List?) ?? const [])
          .whereType<Map>()
          .map(
            (item) =>
                WorkflowTemplate.fromJson(Map<String, dynamic>.from(item)),
          )
          .toList();
    } on RpcError catch (e) {
      setError('Workflow templates failed: [${e.code}] ${e.message}');
    } finally {
      loadingWorkflowTemplates = false;
      notifyListeners();
    }
  }

  Future<String?> createWorkflow({
    required String projectId,
    required String name,
    required String templateId,
    Map<String, dynamic>? config,
  }) async {
    busyWorkflow = true;
    setError(null);
    notifyListeners();
    try {
      final payload = await rpc(
        'workflow.create',
        params: {
          'project_id': projectId,
          'name': name,
          'template_id': templateId,
          'config': ?config,
        },
        timeout: const Duration(seconds: 45),
      );
      final body = (payload['workflow'] as Map?)?.cast<String, dynamic>();
      if (body == null) return null;
      final workflow = WorkflowRecord.fromJson(body);
      workflows.insert(0, workflow);
      setNotice('Workflow created.');
      notifyListeners();
      return workflow.id;
    } on RpcError catch (e) {
      setError('Could not create workflow: [${e.code}] ${e.message}');
      return null;
    } finally {
      busyWorkflow = false;
      notifyListeners();
    }
  }

  Future<bool> updateWorkflow(
    String projectId,
    String workflowId,
    Map<String, dynamic> updates,
  ) async {
    return _workflowRequest(
      'workflow.update',
      {'project_id': projectId, 'workflow_id': workflowId, 'updates': updates},
      'Workflow updated.',
      'Could not update workflow',
    );
  }

  Future<bool> startWorkflow(String projectId, String workflowId) =>
      _workflowRequest(
        'workflow.start',
        {'project_id': projectId, 'workflow_id': workflowId},
        'Workflow started.',
        'Could not start workflow',
      );

  Future<bool> pauseWorkflow(String projectId, String workflowId) =>
      _workflowRequest(
        'workflow.pause',
        {'project_id': projectId, 'workflow_id': workflowId},
        'Workflow paused.',
        'Could not pause workflow',
      );

  Future<bool> resumeWorkflow(String projectId, String workflowId) =>
      _workflowRequest(
        'workflow.resume',
        {'project_id': projectId, 'workflow_id': workflowId},
        'Workflow resumed.',
        'Could not resume workflow',
      );

  Future<bool> cancelWorkflow(String projectId, String workflowId) =>
      _workflowRequest(
        'workflow.cancel',
        {'project_id': projectId, 'workflow_id': workflowId},
        'Workflow cancelled.',
        'Could not cancel workflow',
      );

  Future<bool> retryWorkflow(
    String projectId,
    String workflowId, {
    String stageId = '',
  }) => _workflowRequest(
    'workflow.retry',
    {
      'project_id': projectId,
      'workflow_id': workflowId,
      if (stageId.isNotEmpty) 'stage_id': stageId,
    },
    'Workflow retry queued.',
    'Could not retry workflow',
  );

  Future<bool> deleteWorkflow(String projectId, String workflowId) async {
    busyWorkflow = true;
    notifyListeners();
    try {
      await rpc(
        'workflow.delete',
        params: {'project_id': projectId, 'workflow_id': workflowId},
      );
      workflows.removeWhere((item) => item.id == workflowId);
      workflowArtifacts.remove(_workflowKey(projectId, workflowId));
      setNotice('Workflow deleted.');
      return true;
    } on RpcError catch (e) {
      setError('Could not delete workflow: [${e.code}] ${e.message}');
      return false;
    } finally {
      busyWorkflow = false;
      notifyListeners();
    }
  }

  Future<bool> _workflowRequest(
    String method,
    Map<String, dynamic> params,
    String success,
    String failure,
  ) async {
    busyWorkflow = true;
    setError(null);
    notifyListeners();
    try {
      await rpc(method, params: params, timeout: const Duration(seconds: 45));
      setNotice(success);
      await refreshWorkflows();
      final projectId = params['project_id']?.toString() ?? '';
      final workflowId = params['workflow_id']?.toString() ?? '';
      if (projectId.isNotEmpty && workflowId.isNotEmpty) {
        await loadWorkflow(projectId, workflowId);
      }
      return true;
    } on RpcError catch (e) {
      setError('$failure: [${e.code}] ${e.message}');
      return false;
    } finally {
      busyWorkflow = false;
      notifyListeners();
    }
  }

  Future<bool> loadWorkflow(String projectId, String workflowId) async {
    try {
      final payload = await rpc(
        'workflow.get',
        params: {'project_id': projectId, 'workflow_id': workflowId},
        timeout: const Duration(seconds: 60),
      );
      final raw = payload['workflow'];
      if (raw is Map) {
        final workflow = WorkflowRecord.fromJson(
          Map<String, dynamic>.from(raw),
        );
        final index = workflows.indexWhere((item) => item.id == workflow.id);
        if (index >= 0) {
          workflows[index] = workflow;
        } else {
          workflows.insert(0, workflow);
        }
      }
      final artifacts = payload['artifacts'];
      if (artifacts is Map) {
        workflowArtifacts[_workflowKey(projectId, workflowId)] =
            Map<String, dynamic>.from(artifacts);
      }
      notifyListeners();
      return true;
    } on RpcError catch (e) {
      setError('Workflow details failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Map<String, dynamic>? workflowArtifactsFor(
    String projectId,
    String workflowId,
  ) => workflowArtifacts[_workflowKey(projectId, workflowId)];

  Future<bool> saveWorkflowTemplate(Map<String, dynamic> payload) async {
    try {
      await rpc(
        'workflow.templates.save',
        params: {'template': payload},
        timeout: const Duration(seconds: 45),
      );
      await refreshWorkflowTemplates();
      setNotice('Workflow template saved.');
      return true;
    } on RpcError catch (e) {
      setError('Template save failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> duplicateWorkflowTemplate(String templateId) async {
    try {
      await rpc(
        'workflow.templates.duplicate',
        params: {'template_id': templateId},
      );
      await refreshWorkflowTemplates();
      setNotice('Template duplicated.');
      return true;
    } on RpcError catch (e) {
      setError('Template duplicate failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> deleteWorkflowTemplate(String templateId) async {
    try {
      await rpc(
        'workflow.templates.delete',
        params: {'template_id': templateId},
      );
      await refreshWorkflowTemplates();
      setNotice('Template deleted.');
      return true;
    } on RpcError catch (e) {
      setError('Template delete failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  // ------------------------------------------------------- Autonomous Creator
  AutonomyDashboard? autonomyDashboard;
  bool loadingAutonomy = false;
  bool busyAutonomy = false;

  Future<void> refreshAutonomy({String projectId = ''}) async {
    loadingAutonomy = true;
    notifyListeners();
    try {
      final payload = await rpc(
        'autonomy.dashboard',
        params: {if (projectId.isNotEmpty) 'project_id': projectId},
        timeout: const Duration(seconds: 60),
      );
      autonomyDashboard = AutonomyDashboard.fromJson(payload);
    } on RpcError catch (e) {
      setError('Autonomous Creator failed: [${e.code}] ${e.message}');
    } finally {
      loadingAutonomy = false;
      notifyListeners();
    }
  }

  Future<bool> saveAutonomyGoals(Map<String, dynamic> goals) async {
    busyAutonomy = true;
    setError(null);
    notifyListeners();
    try {
      await rpc(
        'autonomy.goals.save',
        params: {'goals': goals},
        timeout: const Duration(seconds: 30),
      );
      await refreshAutonomy();
      setNotice('Creator goals saved.');
      return true;
    } on RpcError catch (e) {
      setError('Creator goals failed: [${e.code}] ${e.message}');
      return false;
    } finally {
      busyAutonomy = false;
      notifyListeners();
    }
  }

  Future<String?> createAutonomyPlan({
    required String projectId,
    required String query,
    String provider = '',
    bool? autoRun,
  }) async {
    busyAutonomy = true;
    setError(null);
    notifyListeners();
    try {
      final payload = await rpc(
        'autonomy.plan.create',
        params: {
          'project_id': projectId,
          'query': query,
          if (provider.isNotEmpty) 'provider': provider,
          'auto_run': ?autoRun,
        },
        timeout: const Duration(seconds: 60),
      );
      final raw = payload['plan'];
      final id = raw is Map ? raw['id']?.toString() : null;
      await refreshAutonomy(projectId: projectId);
      setNotice('Autonomous plan created.');
      return id;
    } on RpcError catch (e) {
      setError('Autonomous plan failed: [${e.code}] ${e.message}');
      return null;
    } finally {
      busyAutonomy = false;
      notifyListeners();
    }
  }

  Future<bool> autonomyPlanAction(
    String method,
    String planId, {
    Map<String, dynamic> extra = const {},
    String success = 'Autonomous plan updated.',
  }) async {
    busyAutonomy = true;
    setError(null);
    notifyListeners();
    try {
      await rpc(
        method,
        params: {'plan_id': planId, ...extra},
        timeout: const Duration(seconds: 60),
      );
      await refreshAutonomy();
      setNotice(success);
      return true;
    } on RpcError catch (e) {
      setError('Autonomous action failed: [${e.code}] ${e.message}');
      return false;
    } finally {
      busyAutonomy = false;
      notifyListeners();
    }
  }

  Future<bool> reviewAutonomyPlan(
    String planId, {
    required String decision,
    required String reviewer,
    String note = '',
  }) => autonomyPlanAction(
    'autonomy.plan.review',
    planId,
    extra: {'decision': decision, 'reviewer': reviewer, 'note': note},
    success: 'Canonical review recorded: $decision',
  );

  // ================================================================= UX layer ==
  // AI Auto Clipper (one-click production) + Video Review hub. Both talk to
  // the existing engine pipeline (oneclick.start → autoproduce queue job and
  // reviewhub.list); nothing is cached across engine restarts without a
  // fresh fetch.

  /// In-flight pipeline job id after `oneclick.start`, for the progress page.
  String? pipelineJobId;

  /// The project the pipeline is working on (for navigation + result screen).
  String? pipelineProjectId;

  /// Rows of the Video Review center, aggregated by the engine from real
  /// render/review/compliance/publish records.
  List<ReviewHubItem> reviewHub = [];
  bool loadingReviewHub = false;

  JobInfo? get pipelineJob {
    final id = pipelineJobId;
    return id == null ? null : jobs[id];
  }

  Future<String?> startOneClick({
    required String name,
    required String sourcePath,
    required int maxClips,
    required Map<String, dynamic> options,
  }) async {
    setError(null);
    try {
      final payload = await rpc(
        'oneclick.start',
        params: {
          'name': name,
          'source_path': sourcePath,
          'max_clips': maxClips,
          ...options,
        },
        timeout: const Duration(minutes: 2),
      );
      final body = payload as Map;
      final project = ProjectSummary.fromJson(
        (body['project'] as Map?)?.cast<String, dynamic>() ?? const {},
      );
      final jobsList = (body['jobs'] as List?) ?? const [];
      if (jobsList.isNotEmpty) {
        final first = JobInfo.fromJson(
          Map<String, dynamic>.from(jobsList.first as Map),
        );
        pipelineJobId = first.id;
        pipelineProjectId = project.id;
        // The pipeline job lives in the QUEUE, so jobs.list will not return
        // it. Register it locally now so the progress panel appears on the
        // click instead of waiting for the first job.update event.
        jobs[first.id] = first;
        notifyListeners();
      }
      await Future.wait([refreshProjects(), refreshQueue()]);
      return null;
    } on RpcError catch (e) {
      setError('Could not start AI processing: [${e.code}] ${e.message}');
      return '[${e.code}] ${e.message}';
    }
  }

  Future<List<ReviewHubItem>?> loadReviewHub() async {
    loadingReviewHub = true;
    notifyListeners();
    try {
      final payload = await rpc(
        'reviewhub.list',
        timeout: const Duration(seconds: 60),
      );
      reviewHub =
          ((payload as Map)['items'] as List?)
              ?.whereType<Map>()
              .map((i) => ReviewHubItem.fromJson(Map<String, dynamic>.from(i)))
              .toList() ??
          const [];
      return reviewHub;
    } on RpcError catch (e) {
      setError('Video review failed: [${e.code}] ${e.message}');
      return null;
    } finally {
      loadingReviewHub = false;
      notifyListeners();
    }
  }

  /// Approve / reject / reset ONE render in the review hub. The decision is
  /// persisted engine-side (reviewhub.decide) and the hub is re-fetched so
  /// statuses reflect what was actually recorded.
  Future<bool> decideReviewHub(
    ReviewHubItem item,
    String decision, {
    String note = '',
  }) async {
    try {
      await rpc(
        'reviewhub.decide',
        params: {
          'render_id': item.renderId,
          'decision': decision,
          'reviewer': 'user',
          'note': note,
        },
      );
      setNotice(switch (decision) {
        'approved' => 'Clip approved.',
        'rejected' => 'Clip rejected (recoverable).',
        'needs_revision' => 'Clip marked as needing revision.',
        _ => 'Clip set back to ready for review.',
      });
      await loadReviewHub();
      return true;
    } on RpcError catch (e) {
      setError('Review decision failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  /// Open the Windows folder containing one rendered clip (engine validates
  /// the path is inside the workspace — never an arbitrary path).
  Future<void> openRenderFolder(ReviewHubItem item) async {
    try {
      await rpc('storage.open', params: {'path': item.filePath});
    } on RpcError catch (e) {
      setError('Could not open folder: [${e.code}] ${e.message}');
    }
  }

  /// Publish state for one render, from the engine's persisted publish index.
  Future<String?> publishRenderFromHub(
    ReviewHubItem item, {
    required Map<String, dynamic> metadata,
  }) async {
    final err = await publishToYouTube(
      item.projectId,
      renderId: item.renderId,
      metadata: metadata,
    );
    return err;
  }

  // ------------------------------------- Milestone A2: assets + research
  final Map<String, List<CreatorAsset>> assets = {};
  final Map<String, ProjectResearch> researchDocs = {};
  List<ProjectOverview> projectOverviews = [];
  bool loadingAssets = false;
  bool loadingResearch = false;

  /// The canonical asset registry for one project (engine reconciles it with
  /// the files actually on disk before answering).
  Future<List<CreatorAsset>?> loadAssets(String projectId) async {
    loadingAssets = true;
    notifyListeners();
    try {
      final payload = await rpc(
        'assets.list',
        params: {'project_id': projectId},
      );
      assets[projectId] = ((payload['assets'] as List?) ?? const [])
          .whereType<Map>()
          .map((a) => CreatorAsset.fromJson(Map<String, dynamic>.from(a)))
          .toList();
      return assets[projectId];
    } on RpcError catch (e) {
      setError('Assets failed: [${e.code}] ${e.message}');
      return null;
    } finally {
      loadingAssets = false;
      notifyListeners();
    }
  }

  /// Delete one asset's file. The engine re-validates ownership; a refusal is
  /// shown as an error instead of pretending the file is gone.
  Future<bool> deleteAsset(String projectId, CreatorAsset asset) async {
    try {
      await rpc(
        'assets.delete',
        params: {'project_id': projectId, 'asset_id': asset.id},
      );
      setNotice('Deleted ${asset.originalFilename}.');
      await loadAssets(projectId);
      return true;
    } on RpcError catch (e) {
      setError('Delete failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<ProjectResearch?> loadResearch(String projectId) async {
    loadingResearch = true;
    notifyListeners();
    try {
      final payload = await rpc(
        'research.get',
        params: {'project_id': projectId},
      );
      researchDocs[projectId] = ProjectResearch.fromJson(
        (payload['research'] as Map<String, dynamic>?) ?? const {},
      );
      return researchDocs[projectId];
    } on RpcError catch (e) {
      setError('Research load failed: [${e.code}] ${e.message}');
      return null;
    } finally {
      loadingResearch = false;
      notifyListeners();
    }
  }

  Future<bool> addResearchTopic(
    String projectId,
    String title, {
    String summary = '',
  }) async {
    try {
      await rpc(
        'research.add',
        params: {
          'project_id': projectId,
          'kind': 'topics',
          'title': title,
          'summary': summary,
        },
      );
      await loadResearch(projectId);
      return true;
    } on RpcError catch (e) {
      setError('Could not add topic: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> addResearchNote(
    String projectId,
    String text, {
    String? topicId,
  }) async {
    try {
      final params = <String, dynamic>{
        'project_id': projectId,
        'kind': 'notes',
        'text': text,
      };
      if (topicId != null) params['topic_id'] = topicId;
      await rpc('research.add', params: params);
      await loadResearch(projectId);
      return true;
    } on RpcError catch (e) {
      setError('Could not add note: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> deleteResearchItem(
    String projectId,
    String kind,
    String id,
  ) async {
    try {
      await rpc(
        'research.delete',
        params: {'project_id': projectId, 'kind': kind, 'id': id},
      );
      await loadResearch(projectId);
      return true;
    } on RpcError catch (e) {
      setError('Could not delete: [${e.code}] ${e.message}');
      return false;
    }
  }

  // ------------------------------- Milestone C: internet research
  ResearchProviderStatus? researchProviders;
  bool loadingResearchProviders = false;

  /// Provider capabilities and configuration. The engine never returns key
  /// material, only whether a key is stored and a masked hint.
  Future<void> loadResearchProviders() async {
    loadingResearchProviders = true;
    notifyListeners();
    try {
      final payload = await rpc('research.providers');
      final research = Map<String, dynamic>.from(
        (payload['research'] as Map?) ?? const {},
      );
      research['keys'] = payload['keys'] ?? const {};
      researchProviders = ResearchProviderStatus.fromJson(research);
    } on RpcError catch (e) {
      setError('Research providers failed: [${e.code}] ${e.message}');
    } finally {
      loadingResearchProviders = false;
      notifyListeners();
    }
  }

  Future<bool> saveResearchProviderKey(String provider, String key) async {
    try {
      await rpc(
        'research.provider.key.set',
        params: {'provider': provider, 'key': key},
      );
      setNotice('Research provider key saved (DPAPI, this Windows user).');
      await loadResearchProviders();
      return true;
    } on RpcError catch (e) {
      setError('Could not save key: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> clearResearchProviderKey(String provider) async {
    try {
      await rpc('research.provider.key.clear', params: {'provider': provider});
      await loadResearchProviders();
      return true;
    } on RpcError catch (e) {
      setError('Could not clear key: [${e.code}] ${e.message}');
      return false;
    }
  }

  /// Start a provider search. Returns the job id; results are persisted by the
  /// engine in the project's search history when the job finishes.
  Future<String?> startResearchSearch(
    String projectId, {
    required String query,
    String capability = 'web_search',
    String? provider,
    String? topicId,
    int limit = 10,
  }) async {
    try {
      final params = <String, dynamic>{
        'project_id': projectId,
        'query': query,
        'capability': capability,
        'limit': limit,
      };
      if (provider != null && provider.isNotEmpty) {
        params['provider'] = provider;
      }
      if (topicId != null) params['topic_id'] = topicId;
      final payload = await rpc('research.search', params: params);
      final job = JobInfo.fromJson(
        Map<String, dynamic>.from(payload['job'] as Map? ?? const {}),
      );
      jobs[job.id] = job;
      if (payload['already_running'] == true) {
        setNotice('A research search is already running for this project.');
      }
      notifyListeners();
      return job.id;
    } on RpcError catch (e) {
      setError('Search failed: [${e.code}] ${e.message}');
      return null;
    }
  }

  Future<String?> fetchResearchSource(
    String projectId,
    String url, {
    String? sourceId,
  }) async {
    try {
      final params = <String, dynamic>{'project_id': projectId, 'url': url};
      if (sourceId != null) params['source_id'] = sourceId;
      final payload = await rpc('research.fetch', params: params);
      final job = JobInfo.fromJson(
        Map<String, dynamic>.from(payload['job'] as Map? ?? const {}),
      );
      jobs[job.id] = job;
      notifyListeners();
      return job.id;
    } on RpcError catch (e) {
      setError('Retrieval failed: [${e.code}] ${e.message}');
      return null;
    }
  }

  /// Add a source through the deduplicating endpoint. Returns the stored item
  /// (with `deduplicated` set when an equivalent source already existed).
  Future<Map<String, dynamic>?> saveResearchSource(
    String projectId,
    Map<String, dynamic> item,
  ) async {
    try {
      final payload = await rpc(
        'research.source.add',
        params: {'project_id': projectId, 'item': item},
      );
      final stored = Map<String, dynamic>.from(
        payload['item'] as Map? ?? const {},
      );
      if (payload['deduplicated'] == true) {
        setNotice('That source was already saved; provenance was merged.');
      }
      await loadResearch(projectId);
      return stored;
    } on RpcError catch (e) {
      setError('Could not save source: [${e.code}] ${e.message}');
      return null;
    }
  }

  Future<bool> addResearchItem(
    String projectId,
    String kind,
    Map<String, dynamic> item,
  ) async {
    try {
      await rpc(
        'research.add',
        params: {'project_id': projectId, 'kind': kind, 'item': item},
      );
      await loadResearch(projectId);
      return true;
    } on RpcError catch (e) {
      setError('Could not save: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> updateResearchItem(
    String projectId,
    String kind,
    String id,
    Map<String, dynamic> item,
  ) async {
    try {
      await rpc(
        'research.update',
        params: {'project_id': projectId, 'kind': kind, 'id': id, 'item': item},
      );
      await loadResearch(projectId);
      return true;
    } on RpcError catch (e) {
      setError('Could not update: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<List<Map<String, dynamic>>?> extractResearchClaims(
    String projectId,
    String sourceId,
  ) async {
    try {
      final payload = await rpc(
        'research.claims',
        params: {'project_id': projectId, 'source_id': sourceId},
      );
      return ((payload['candidates'] as List?) ?? const [])
          .whereType<Map>()
          .map((e) => Map<String, dynamic>.from(e))
          .toList();
    } on RpcError catch (e) {
      setError('Claim extraction failed: [${e.code}] ${e.message}');
      return null;
    }
  }

  Future<bool> generateResearchReport(String projectId, {String? title}) async {
    try {
      final params = <String, dynamic>{'project_id': projectId};
      if (title != null && title.isNotEmpty) params['title'] = title;
      await rpc('research.report', params: params);
      await loadResearch(projectId);
      return true;
    } on RpcError catch (e) {
      setError('Report failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<List<Map<String, dynamic>>?> suggestResearchIdeas(
    String projectId,
  ) async {
    try {
      final payload = await rpc(
        'research.ideas',
        params: {'project_id': projectId},
      );
      return ((payload['proposals'] as List?) ?? const [])
          .whereType<Map>()
          .map((e) => Map<String, dynamic>.from(e))
          .toList();
    } on RpcError catch (e) {
      setError('Idea suggestions failed: [${e.code}] ${e.message}');
      return null;
    }
  }

  /// Per-project counts for the dashboard, computed engine-side from the
  /// durable queue, the canonical review store, the asset registry and the
  /// publication ledger.
  Future<void> loadProjectOverviews() async {
    try {
      final payload = await rpc('projects.overview');
      projectOverviews = ((payload['projects'] as List?) ?? const [])
          .whereType<Map>()
          .map((p) => ProjectOverview.fromJson(Map<String, dynamic>.from(p)))
          .toList();
      notifyListeners();
    } on RpcError catch (e) {
      setError('Project overview failed: [${e.code}] ${e.message}');
    }
  }

  ProjectOverview? overviewFor(String projectId) {
    for (final overview in projectOverviews) {
      if (overview.projectId == projectId) return overview;
    }
    return null;
  }

  // ------------------------------------------------- Milestone D: rankings
  final Map<String, List<RankingSummary>> rankingSummaries = {};
  final Map<String, RankingDetail> rankingDetails = {};
  bool loadingRankings = false;

  String _rankingKey(String projectId, String rankingId) =>
      '$projectId:$rankingId';

  RankingDetail? rankingFor(String projectId, String rankingId) =>
      rankingDetails[_rankingKey(projectId, rankingId)];

  Future<List<RankingSummary>?> loadRankings(String projectId) async {
    loadingRankings = true;
    notifyListeners();
    try {
      final payload = await rpc(
        'rankings.list',
        params: {'project_id': projectId},
      );
      rankingSummaries[projectId] = ((payload['rankings'] as List?) ?? const [])
          .whereType<Map>()
          .map((e) => RankingSummary.fromJson(Map<String, dynamic>.from(e)))
          .toList();
      return rankingSummaries[projectId];
    } on RpcError catch (e) {
      setError('Rankings failed: [${e.code}] ${e.message}');
      return null;
    } finally {
      loadingRankings = false;
      notifyListeners();
    }
  }

  Future<RankingDetail?> loadRanking(String projectId, String rankingId) async {
    try {
      final payload = await rpc(
        'rankings.get',
        params: {'project_id': projectId, 'ranking_id': rankingId},
      );
      final ranking = RankingDetail.fromJson(
        Map<String, dynamic>.from(payload['ranking'] as Map? ?? const {}),
      );
      rankingDetails[_rankingKey(projectId, rankingId)] = ranking;
      notifyListeners();
      return ranking;
    } on RpcError catch (e) {
      setError('Ranking load failed: [${e.code}] ${e.message}');
      return null;
    }
  }

  void _applyRanking(String projectId, Map<String, dynamic>? raw) {
    if (raw == null) return;
    final ranking = RankingDetail.fromJson(raw);
    rankingDetails[_rankingKey(projectId, ranking.id)] = ranking;
    notifyListeners();
  }

  Future<RankingDetail?> createRanking(
    String projectId, {
    required String title,
    String? topicId,
    String format = 'top5',
    int? entryCount,
    String orientation = 'vertical',
  }) async {
    try {
      final params = <String, dynamic>{
        'project_id': projectId,
        'title': title,
        'format': format,
        'orientation': orientation,
      };
      if (topicId != null && topicId.isNotEmpty) params['topic_id'] = topicId;
      if (entryCount != null) params['entry_count'] = entryCount;
      final payload = await rpc('rankings.create', params: params);
      final ranking = RankingDetail.fromJson(
        Map<String, dynamic>.from(payload['ranking'] as Map? ?? const {}),
      );
      _applyRanking(
        projectId,
        (payload['ranking'] as Map?)?.cast<String, dynamic>(),
      );
      await loadRankings(projectId);
      setNotice('Ranking draft created.');
      return ranking;
    } on RpcError catch (e) {
      setError('Could not create ranking: [${e.code}] ${e.message}');
      return null;
    }
  }

  Future<bool> updateRanking(
    String projectId,
    String rankingId,
    Map<String, dynamic> changes,
  ) async {
    try {
      final payload = await rpc(
        'rankings.update',
        params: {'project_id': projectId, 'ranking_id': rankingId, ...changes},
      );
      _applyRanking(
        projectId,
        (payload['ranking'] as Map?)?.cast<String, dynamic>(),
      );
      await loadRankings(projectId);
      // The decision is written to the canonical clip review store, so refresh
      // the hub as well; otherwise its row keeps the pre-decision status.
      await loadReviewHub();
      return true;
    } on RpcError catch (e) {
      setError('Ranking update failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> deleteRanking(String projectId, String rankingId) async {
    try {
      await rpc(
        'rankings.delete',
        params: {'project_id': projectId, 'ranking_id': rankingId},
      );
      rankingDetails.remove(_rankingKey(projectId, rankingId));
      await loadRankings(projectId);
      return true;
    } on RpcError catch (e) {
      setError('Delete failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> addRankingCandidate(
    String projectId,
    String rankingId,
    Map<String, dynamic> candidate,
  ) async {
    try {
      final payload = await rpc(
        'rankings.candidate.add',
        params: {
          'project_id': projectId,
          'ranking_id': rankingId,
          ...candidate,
        },
      );
      _applyRanking(
        projectId,
        (payload['ranking'] as Map?)?.cast<String, dynamic>(),
      );
      await loadRankings(projectId);
      await loadReviewHub();
      return true;
    } on RpcError catch (e) {
      setError('Could not add candidate: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> updateRankingCandidate(
    String projectId,
    String rankingId,
    String candidateId,
    Map<String, dynamic> changes,
  ) async {
    try {
      final payload = await rpc(
        'rankings.candidate.update',
        params: {
          'project_id': projectId,
          'ranking_id': rankingId,
          'candidate_id': candidateId,
          ...changes,
        },
      );
      _applyRanking(
        projectId,
        (payload['ranking'] as Map?)?.cast<String, dynamic>(),
      );
      return true;
    } on RpcError catch (e) {
      setError('Candidate update failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> deleteRankingCandidate(
    String projectId,
    String rankingId,
    String candidateId,
  ) async {
    try {
      final payload = await rpc(
        'rankings.candidate.delete',
        params: {
          'project_id': projectId,
          'ranking_id': rankingId,
          'candidate_id': candidateId,
        },
      );
      _applyRanking(
        projectId,
        (payload['ranking'] as Map?)?.cast<String, dynamic>(),
      );
      return true;
    } on RpcError catch (e) {
      setError('Candidate delete failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<Map<String, dynamic>?> discoverRankingCandidates(
    String projectId,
    String rankingId,
  ) async {
    try {
      final payload = await rpc(
        'rankings.discover',
        params: {'project_id': projectId, 'ranking_id': rankingId},
      );
      _applyRanking(
        projectId,
        (payload['ranking'] as Map?)?.cast<String, dynamic>(),
      );
      await loadRankings(projectId);
      return payload;
    } on RpcError catch (e) {
      setError('Candidate discovery failed: [${e.code}] ${e.message}');
      return null;
    }
  }

  Future<bool> setRankingOrder(
    String projectId,
    String rankingId,
    List<String> order,
  ) async {
    try {
      final payload = await rpc(
        'rankings.order',
        params: {
          'project_id': projectId,
          'ranking_id': rankingId,
          'order': order,
        },
      );
      _applyRanking(
        projectId,
        (payload['ranking'] as Map?)?.cast<String, dynamic>(),
      );
      await loadRankings(projectId);
      return true;
    } on RpcError catch (e) {
      setError('Order failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<Map<String, dynamic>?> suggestRankingOrder(
    String projectId,
    String rankingId, {
    bool apply = false,
  }) async {
    try {
      final payload = await rpc(
        'rankings.suggest',
        params: {
          'project_id': projectId,
          'ranking_id': rankingId,
          'apply': apply,
        },
      );
      if (apply) {
        _applyRanking(
          projectId,
          (payload['ranking'] as Map?)?.cast<String, dynamic>(),
        );
        await loadRankings(projectId);
      }
      return payload;
    } on RpcError catch (e) {
      setError('Suggestion failed: [${e.code}] ${e.message}');
      return null;
    }
  }

  Future<bool> generateRankingScript(String projectId, String rankingId) async {
    try {
      final payload = await rpc(
        'rankings.script',
        params: {'project_id': projectId, 'ranking_id': rankingId},
      );
      _applyRanking(
        projectId,
        (payload['ranking'] as Map?)?.cast<String, dynamic>(),
      );
      await loadRankings(projectId);
      return true;
    } on RpcError catch (e) {
      setError('Script failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> updateRankingSection(
    String projectId,
    String rankingId,
    String sectionId,
    Map<String, dynamic> changes,
  ) async {
    try {
      final payload = await rpc(
        'rankings.script.update',
        params: {
          'project_id': projectId,
          'ranking_id': rankingId,
          'section_id': sectionId,
          ...changes,
        },
      );
      _applyRanking(
        projectId,
        (payload['ranking'] as Map?)?.cast<String, dynamic>(),
      );
      return true;
    } on RpcError catch (e) {
      setError('Script edit failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> generateRankingPlan(String projectId, String rankingId) async {
    try {
      final payload = await rpc(
        'rankings.plan',
        params: {'project_id': projectId, 'ranking_id': rankingId},
      );
      _applyRanking(
        projectId,
        (payload['ranking'] as Map?)?.cast<String, dynamic>(),
      );
      await loadRankings(projectId);
      return true;
    } on RpcError catch (e) {
      setError('Production plan failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> updateRankingPlanSegment(
    String projectId,
    String rankingId,
    String segmentId,
    Map<String, dynamic> changes,
  ) async {
    try {
      final payload = await rpc(
        'rankings.plan.update',
        params: {
          'project_id': projectId,
          'ranking_id': rankingId,
          'segment_id': segmentId,
          ...changes,
        },
      );
      _applyRanking(
        projectId,
        (payload['ranking'] as Map?)?.cast<String, dynamic>(),
      );
      return true;
    } on RpcError catch (e) {
      setError('Plan edit failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> startRankingRender(String projectId, String rankingId) async {
    setError(null);
    try {
      await rpc(
        'rankings.render.start',
        params: {'project_id': projectId, 'ranking_id': rankingId},
      );
      await refreshJobs();
      return true;
    } on RpcError catch (e) {
      setError('Could not render ranking: [${e.code}] ${e.message}');
      return false;
    }
  }

  Future<bool> reviewRanking(
    String projectId,
    String rankingId,
    String decision,
    String reviewer, {
    String note = '',
  }) async {
    try {
      final payload = await rpc(
        'rankings.review',
        params: {
          'project_id': projectId,
          'ranking_id': rankingId,
          'decision': decision,
          'reviewer': reviewer,
          'note': note,
        },
      );
      _applyRanking(
        projectId,
        (payload['ranking'] as Map?)?.cast<String, dynamic>(),
      );
      await loadRankings(projectId);
      return true;
    } on RpcError catch (e) {
      setError('Review failed: [${e.code}] ${e.message}');
      return false;
    }
  }

  // --------------------------------------------------------------- UX end
}
