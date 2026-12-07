import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';

import 'package:ai_clipper/engine/protocol.dart';
import 'package:ai_clipper/models/models.dart';
import 'package:ai_clipper/state/app_state.dart';
import 'package:ai_clipper/ui/pages/dashboard_page.dart';
import 'package:ai_clipper/ui/pages/diagnostics_page.dart';
import 'package:ai_clipper/ui/pages/editor_page.dart';
import 'package:ai_clipper/ui/pages/locked_page.dart';
import 'package:ai_clipper/ui/pages/project_detail_page.dart';
import 'package:ai_clipper/ui/pages/ranking_page.dart';
import 'package:ai_clipper/ui/pages/review_page.dart';
import 'package:ai_clipper/ui/pages/settings_page.dart';
import 'package:ai_clipper/ui/shell.dart';

import 'fakes.dart';

AppState _readyState(FakeGateway gateway) {
  final state = AppState(gateway: gateway);
  return state;
}

Future<AppState> _pumpShell(
  WidgetTester tester, {
  required FakeGateway gateway,
  List<Map<String, dynamic>>? projects,
}) async {
  final state = _readyState(gateway);
  gateway.responses.addAll({
    'engine.info': fakeEngineInfoJson(),
    'settings.get': {'settings': fakeSettingsJson()},
    'system.info': fakeSystemInfoJson(),
    'projects.list': {'projects': projects ?? <dynamic>[]},
    'storage.stats': {
      'data_root': r'C:\fake\workspace',
      'per_dir': <dynamic>[],
      'total_bytes': 0,
      'disk': {'total_bytes': 1, 'free_bytes': 1},
    },
  });
  await state.initialize();
  await tester.pumpWidget(
    ChangeNotifierProvider<AppState>.value(
      value: state,
      child: const MaterialApp(home: ShellPage()),
    ),
  );
  await tester.pumpAndSettle();
  // Unmount at teardown so DashboardPage's periodic refresh timer is cancelled.
  addTearDown(() async {
    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
  });
  return state;
}

void main() {
  testWidgets('shell shows seven primary sections plus advanced tools', (
    tester,
  ) async {
    await _pumpShell(tester, gateway: FakeGateway());

    expect(find.byKey(const ValueKey('brand-mark')), findsOneWidget);
    // The rail is collapsed at this test surface, so destinations are
    // identified by their tooltip (which is their label).
    for (final label in const [
      'Dashboard',
      'Projects & Videos',
      'Create Clips',
      'Review & Edit',
      'Publish',
      'Analytics',
      'Settings',
      'Advanced & Experimental',
    ]) {
      expect(find.byTooltip(label), findsOneWidget, reason: 'missing $label');
    }
    // Related pages stay reachable as tabs. Each section builds only its own
    // tabs, so the primary rail stays short.
    const sectionTabs = {
      'Projects & Videos': ['Projects', 'Media Library'],
      'Create Clips': ['Clip Workflow', 'Batch', 'Clip Finder'],
      'Review & Edit': ['Video Review', 'Project Review', 'Editor'],
      'Publish': ['YouTube', 'Campaigns'],
      'Settings': ['Preferences', 'Diagnostics'],
      'Advanced & Experimental': [
        'Research',
        'Ranking Studio',
        'Workflows',
        'Autonomous Creator',
      ],
    };
    for (final entry in sectionTabs.entries) {
      await tester.tap(find.byTooltip(entry.key));
      await tester.pumpAndSettle();
      for (final tab in entry.value) {
        expect(
          find.widgetWithText(ChoiceChip, tab),
          findsOneWidget,
          reason: 'missing ${entry.key} · $tab',
        );
      }
    }
    // Optional tools are not just hidden: the boundary is visible and explains
    // that the core journey does not depend on them.
    await tester.tap(find.byTooltip('Advanced & Experimental'));
    await tester.pumpAndSettle();
    expect(
      find.textContaining('Advanced & experimental: optional'),
      findsOneWidget,
    );
    expect(find.text('SOON'), findsNothing);
    // The generated-video feature is gone from the product.
    expect(find.text('Create Video'), findsNothing);
    expect(find.text('Local Engine'), findsNothing);
  });

  testWidgets('analytics opens as a real page, not a locked placeholder', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['analytics.get'] = fakeAnalyticsEmptyJson();
    await _pumpShell(tester, gateway: gateway);

    await tester.tap(find.byIcon(Icons.insights_outlined));
    await tester.pumpAndSettle();

    expect(find.text('Nothing to report yet'), findsOneWidget);
    expect(gateway.methodsCalled.contains('analytics.get'), isTrue);
  });

  testWidgets('media library opens as a real page with empty state', (
    tester,
  ) async {
    await _pumpShell(tester, gateway: FakeGateway());

    await tester.tap(find.byTooltip('Projects & Videos'));
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(ChoiceChip, 'Media Library'));
    await tester.pumpAndSettle();

    expect(find.widgetWithText(ChoiceChip, 'Media Library'), findsOneWidget);
    expect(find.text('No imported media'), findsOneWidget);
  });

  testWidgets('clip finder opens as a real page with empty state', (
    tester,
  ) async {
    final gateway = FakeGateway();
    await _pumpShell(tester, gateway: gateway);

    await tester.tap(find.byTooltip('Create Clips'));
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(ChoiceChip, 'Clip Finder'));
    await tester.pumpAndSettle();

    expect(find.text('AI Clip Finder'), findsOneWidget);
    expect(find.textContaining('Nothing to find clips in'), findsOneWidget);
    // The page fetches llm.info for the scorer availability note.
    expect(gateway.methodsCalled.contains('llm.info'), isTrue);
  });

  testWidgets(
    'dashboard shows quick actions, engine version and live metrics',
    (tester) async {
      await _pumpShell(tester, gateway: FakeGateway());

      // The dashboard is the default section.
      await tester.pumpAndSettle();

      // A first-run card explains the journey before the detailed dashboard.
      expect(find.text('Start here'), findsOneWidget);
      expect(find.textContaining('Choose a video and press'), findsOneWidget);
      // The two primary workflow buttons also remain available.
      expect(find.text('Create clips'), findsOneWidget);
      expect(find.text('Review videos'), findsOneWidget);

      // The dashboard lists production state first, so the engine card is
      // below the fold; scroll the dashboard list (the tab strip has its own
      // horizontal ListView) until it is built.
      await tester.scrollUntilVisible(
        find.text('Local Engine'),
        300.0,
        scrollable: find
            .descendant(
              of: find.byType(ListView).first,
              matching: find.byType(Scrollable),
            )
            .first,
      );
      expect(find.textContaining('v0.1.0', findRichText: true), findsWidgets);
      await tester.scrollUntilVisible(
        find.textContaining('Fake Ryzen 7 7435HS'),
        300.0,
        scrollable: find
            .descendant(
              of: find.byType(ListView).first,
              matching: find.byType(Scrollable),
            )
            .first,
      );
      expect(find.textContaining('Fake Ryzen 7 7435HS'), findsOneWidget);
    },
  );

  testWidgets('dashboard counts come from persisted queue and review state', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['queue.list'] = fakeQueueOverviewJson(
      jobs: [
        fakeQueueJobJson(
          id: 'q-run',
          status: 'running',
          progress: 40,
          message: 'Encoding',
        ),
        fakeQueueJobJson(
          id: 'q-fail',
          status: 'failed',
          message: 'encode failed',
          error: 'ffmpeg exited 1',
          finishedAt: '2026-11-05T10:00:00Z',
        ),
      ],
    );
    gateway.responses['reviewhub.list'] = {
      'items': [
        {
          'id': 'r-1',
          'project_id': 'p1',
          'project_name': 'Existing',
          'hub_status': 'ready_review',
          'origin': 'clip',
          'clip_id': 'c001',
        },
        {
          'id': 'r-2',
          'project_id': 'p1',
          'project_name': 'Existing',
          'hub_status': 'published',
          'origin': 'clip',
          'clip_id': 'c002',
        },
      ],
    };
    gateway.responses['youtube.status'] = {
      'status': 'none',
      'scope': '',
      'detail': 'No grant yet',
      'configured': false,
    };
    gateway.responses['analytics.get'] = fakeAnalyticsEmptyJson();
    await _pumpShell(
      tester,
      gateway: gateway,
      projects: [
        {
          'id': 'p1',
          'name': 'Existing',
          'status': 'created',
          'notes': '',
          'created_at': '2026-10-04T00:00:00.000000Z',
          'updated_at': '2026-10-04T00:00:00.000000Z',
        },
      ],
    );
    await tester.pumpAndSettle();

    expect(find.text('Production status'), findsOneWidget);
    expect(gateway.methodsCalled, contains('reviewhub.list'));
    // One render awaits review, one is published, one job runs and one failed.
    expect(find.text('Review videos (1)'), findsOneWidget);
    expect(find.textContaining('1 awaiting review'), findsOneWidget);
    expect(find.textContaining('1 published'), findsOneWidget);
    expect(find.textContaining('Encoding'), findsOneWidget);
    final listScrollable = find
        .descendant(
          of: find.byType(ListView).first,
          matching: find.byType(Scrollable),
        )
        .first;
    await tester.scrollUntilVisible(
      find.text('Retry'),
      300.0,
      scrollable: listScrollable,
    );
    expect(find.text('Failed jobs'), findsWidgets);
    expect(find.text('Retry'), findsOneWidget);
    await tester.scrollUntilVisible(
      find.text('Not configured (no OAuth client)'),
      300.0,
      scrollable: listScrollable,
    );
    expect(find.text('Not configured (no OAuth client)'), findsOneWidget);

    // Retry is a real engine call, not a decorative button.
    await tester.tap(find.text('Retry'));
    await tester.pumpAndSettle();
    expect(gateway.methodsCalled.contains('queue.retry'), isTrue);
  });

  testWidgets('projects page creates a project via dialog', (tester) async {
    final gateway = FakeGateway();
    final state = await _pumpShell(
      tester,
      gateway: gateway,
      projects: [
        {
          'id': 'p1',
          'name': 'Existing',
          'status': 'created',
          'notes': '',
          'created_at': '2026-10-04T00:00:00.000000Z',
          'updated_at': '2026-10-04T00:00:00.000000Z',
        },
      ],
    );

    // Navigate to Projects.
    await tester.tap(find.byTooltip('Projects & Videos'));
    await tester.pumpAndSettle();
    expect(find.text('Existing'), findsOneWidget);

    // Open dialog.
    await tester.tap(find.byIcon(Icons.add).first);
    await tester.pumpAndSettle();
    expect(find.text('Create project'), findsOneWidget);

    await tester.enterText(
      find.widgetWithText(TextFormField, 'Project name'),
      'My New Project',
    );
    await tester.tap(find.widgetWithText(FilledButton, 'Create'));
    await tester.pumpAndSettle();

    final createIndex = gateway.methodsCalled.indexOf('projects.create');
    expect(createIndex, isNot(-1));
    expect(gateway.paramsByCall[createIndex], {'name': 'My New Project'});
    expect(state.lastError, isNull);
  });

  testWidgets('locked page states the phase and shows no fake UI', (
    tester,
  ) async {
    await tester.pumpWidget(
      const MaterialApp(home: LockedPage(label: 'Publishing', phase: 8)),
    );
    expect(find.text('Publishing'), findsOneWidget);
    expect(find.text('Not implemented yet'), findsOneWidget);
    expect(find.textContaining('Phase 8'), findsOneWidget);
  });

  testWidgets('settings page saves through the engine', (tester) async {
    final gateway = FakeGateway();
    final state = _readyState(gateway);
    gateway.responses.addAll({
      'engine.info': fakeEngineInfoJson(),
      'settings.get': {'settings': fakeSettingsJson()},
      'settings.update': {'settings': fakeSettingsJson()},
      'projects.list': {'projects': <dynamic>[]},
      'storage.stats': {'per_dir': <dynamic>[], 'total_bytes': 0},
      'system.info': fakeSystemInfoJson(),
    });
    await state.initialize();
    await tester.pumpWidget(
      ChangeNotifierProvider<AppState>.value(
        value: state,
        child: const MaterialApp(home: SettingsPage()),
      ),
    );
    await tester.pumpAndSettle();

    await tester.scrollUntilVisible(
      find.textContaining('NoClip processes media and transcripts'),
      300,
      scrollable: find.byType(Scrollable).first,
    );
    expect(
      find.textContaining('NoClip processes media and transcripts'),
      findsOneWidget,
    );
    expect(find.textContaining('Phase 1 performs no network'), findsNothing);

    await tester.tap(find.text('Save'));
    await tester.pumpAndSettle();

    final updateIndex = gateway.methodsCalled.indexOf('settings.update');
    expect(updateIndex, isNot(-1));
    expect(gateway.paramsByCall[updateIndex], isNotNull);
  });

  testWidgets('diagnostics page renders checks with statuses', (tester) async {
    final gateway = FakeGateway();
    final state = _readyState(gateway);
    gateway.responses['diag.run'] = fakeDiagJson();
    await state.runDiagnostics();

    await tester.pumpWidget(
      ChangeNotifierProvider<AppState>.value(
        value: state,
        child: const MaterialApp(home: DiagnosticsPage()),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('1 Pass'), findsOneWidget);
    expect(find.text('1 Fail'), findsOneWidget);
    expect(find.text('Engine process'), findsOneWidget);
    expect(find.text('FFmpeg present'), findsOneWidget);
    expect(find.textContaining('ffmpeg not found'), findsOneWidget);
  });

  testWidgets('dashboard shows error banner when engine failed to start', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.lastError = 'Python 3 not found on PATH';
    final state = _readyState(gateway);
    await tester.pumpWidget(
      ChangeNotifierProvider<AppState>.value(
        value: state,
        child: MaterialApp(home: DashboardPage(onNavigate: (_, [_]) {})),
      ),
    );
    await tester.pump();

    expect(
      find.textContaining('Python 3 not found', findRichText: true),
      findsOneWidget,
    );

    // Unmount so DashboardPage's periodic refresh timer is cancelled.
    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
  });

  phase4Tests();
  phase5Tests();
  phase7Tests();
  phase8Tests();
  phase9Tests();
  phase10Tests();
  milestoneA2Tests();
  milestoneBTests();
  milestoneCTests();
}

// ------------------------------------------------------ Milestone A2 (assets)
void milestoneA2Tests() {
  testWidgets('project Assets tab lists the canonical registry', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['assets.list'] = {
      'assets': [
        {
          'id': 'a-1',
          'project_id': 'p1',
          'type': 'imported_media',
          'original_filename': 'source.mp4',
          'path': r'C:\\fake\\workspace\\sources\\p1\\source.mp4',
          'relpath': r'sources\p1\source.mp4',
          'created_at': '2026-11-05T00:00:00Z',
          'origin': 'import',
          'status': 'ready',
          'size_bytes': 2048,
        },
        {
          'id': 'a-2',
          'project_id': 'p1',
          'type': 'render_output',
          'original_filename': 'clip.mp4',
          'path': r'C:\\fake\\workspace\\output\\p1\\clip.mp4',
          'relpath': r'output\p1\clip.mp4',
          'created_at': '2026-11-05T00:00:00Z',
          'origin': 'render',
          'status': 'missing',
          'size_bytes': 0,
        },
      ],
    };
    await _pumpProjectDetail(tester, gateway: gateway);

    await tester.tap(find.text('Assets'));
    await tester.pumpAndSettle();

    expect(find.text('Asset registry'), findsOneWidget);
    expect(find.text('source.mp4'), findsOneWidget);
    expect(find.text('clip.mp4'), findsOneWidget);
    // A missing file is reported as missing, never hidden.
    expect(find.textContaining('MISSING'), findsOneWidget);
    expect(gateway.methodsCalled.contains('assets.list'), isTrue);
  });

  testWidgets('project Research tab adds a topic through the engine', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['research.get'] = {
      'research': {
        'topics': [
          {
            'id': 't-1',
            'title': 'Retention hooks',
            'summary': '',
            'status': 'open',
            'created_at': '2026-11-05T00:00:00Z',
          },
        ],
        'notes': <dynamic>[],
        'sources': <dynamic>[],
        'evidence': <dynamic>[],
        'ideas': <dynamic>[],
        'narratives': <dynamic>[],
      },
    };
    await _pumpProjectDetail(tester, gateway: gateway);

    await tester.tap(find.text('Research'));
    await tester.pumpAndSettle();

    expect(find.text('Topics'), findsOneWidget);
    expect(find.text('Retention hooks'), findsOneWidget);

    await tester.tap(find.text('Add topic'));
    await tester.pumpAndSettle();
    await tester.enterText(
      find.widgetWithText(TextField, 'Topic title'),
      'New angle',
    );
    await tester.tap(find.widgetWithText(FilledButton, 'Add'));
    await tester.pumpAndSettle();

    final index = gateway.methodsCalled.indexOf('research.add');
    expect(index, isNot(-1));
    expect(gateway.paramsByCall[index]!['kind'], 'topics');
    expect(gateway.paramsByCall[index]!['title'], 'New angle');
    expect(gateway.paramsByCall[index]!['project_id'], 'p1');
  });
}

// --------------------------------------------------------------- Phase 4 UI
Map<String, dynamic> _fakeClipDocument() => {
  'project_id': 'p1',
  'scorer': 'heuristic',
  'candidates': [
    {
      'id': 'c001',
      'start': 2.0,
      'end': 10.0,
      'duration_s': 8.0,
      'score': 91.0,
      'components': {'hook': 88.0, 'pacing': 74.0},
      'reason': 'Strong hook',
      'kept': true,
      'selected': false,
      'overridden': false,
      'text_preview': 'Today we measure one thing that actually matters.',
      'segment_ids': [0],
    },
  ],
  'stats': {'kept': 1, 'filtered_out': 0, 'elapsed_s': 0.4},
  'disclaimer': 'Internal ranking - not a virality guarantee',
  'generated_at': '2026-10-05T00:00:00Z',
  'llm': null,
};

Map<String, dynamic> _fakeProjectWithTranscript() => {
  'id': 'p1',
  'name': 'Demo project',
  'created_at': '2026-10-05T00:00:00Z',
  'updated_at': '2026-10-05T00:00:00Z',
  'source_media': {
    'filename': 'demo.mp4',
    'size_bytes': 100,
    'duration_s': 60.0,
    'video': {'width': 1920, 'height': 1080, 'codec': 'h264'},
    'audio': {'codec': 'aac', 'sample_rate': 48000},
    'has_audio': true,
    'copied': true,
  },
  'transcript': {'status': 'ready', 'segment_count': 4},
  'clips': null,
  'renders': null,
  'is_corrupt': false,
};

Future<AppState> _pumpProjectDetail(
  WidgetTester tester, {
  required FakeGateway gateway,
  Map<String, dynamic>? renderResponse,
  Map<String, dynamic>? visionResponse,
  Map<String, dynamic>? projectFraming,
}) async {
  final state = _readyState(gateway);
  gateway.responses.addAll({
    'engine.info': fakeEngineInfoJson(),
    'settings.get': {'settings': fakeSettingsJson()},
    'system.info': fakeSystemInfoJson(),
    'vision.info': visionResponse ?? fakeVisionInfoJson(),
    'storage.stats': {
      'data_root': r'C:\fake\workspace',
      'per_dir': <dynamic>[],
      'total_bytes': 0,
      'disk': {'total_bytes': 1, 'free_bytes': 1},
    },
    'projects.list': {'projects': <dynamic>[]},
    'projects.get': {
      'project': {..._fakeProjectWithTranscript(), 'framing': ?projectFraming},
    },
    'transcript.get': {
      'transcript': {
        'schema_version': 1,
        'status': 'ready',
        'language': 'en',
        'duration_s': 60.0,
        'model_name': 'small',
        'device': 'cpu',
        'segments': <dynamic>[],
      },
    },
    'clips.get': {'clips': _fakeClipDocument()},
    'renders.list': renderResponse ?? {'renders': <dynamic>[]},
  });
  await state.initialize();
  await tester.pumpWidget(
    ChangeNotifierProvider<AppState>.value(
      value: state,
      child: const MaterialApp(home: ProjectDetailPage(projectId: 'p1')),
    ),
  );
  await tester.pumpAndSettle();
  addTearDown(() async {
    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
  });
  return state;
}

void phase4Tests() {
  testWidgets('Auto Edit tab renders with the face-tracker status', (
    tester,
  ) async {
    final gateway = FakeGateway();
    await _pumpProjectDetail(tester, gateway: gateway);

    expect(find.text('Auto Edit'), findsOneWidget);

    await tester.tap(find.text('Auto Edit'));
    await tester.pumpAndSettle();

    expect(find.textContaining('Face tracking ready'), findsOneWidget);
    expect(
      find.textContaining('face_detection_yunet_2023mar.onnx'),
      findsOneWidget,
    );
    expect(find.text('No rendered clips yet'), findsOneWidget);
    expect(find.textContaining('Render all (1)'), findsOneWidget);
  });

  testWidgets('Auto Edit tab lists finished renders with their QC verdict', (
    tester,
  ) async {
    final gateway = FakeGateway();
    await _pumpProjectDetail(
      tester,
      gateway: gateway,
      renderResponse: {
        'renders': [fakeRenderJson()],
      },
    );

    await tester.tap(find.text('Auto Edit'));
    await tester.pumpAndSettle();

    expect(find.text('r-20261005120000-c001  ·  clip c001'), findsOneWidget);
    // The full output path must be shown so the user can find the file.
    expect(
      find.byWidgetPredicate(
        (w) =>
            w is SelectableText &&
            (w.data ?? '').contains('workspace') &&
            (w.data ?? '').endsWith('.mp4'),
      ),
      findsWidgets,
    );
    expect(find.textContaining('1080x1920, 8.0s'), findsOneWidget);
    // The framing line names the style the user chose and what the engine
    // actually composed (a tracked crop, recorded as "face").
    expect(
      find.textContaining('Smart Auto (default) → Tracked crop'),
      findsOneWidget,
    );
    expect(find.textContaining('captions clean (7 lines)'), findsOneWidget);
  });

  testWidgets('a per-clip framing override is saved and used for that clip', (
    tester,
  ) async {
    final gateway = FakeGateway();
    await _pumpProjectDetail(tester, gateway: gateway);

    await tester.tap(find.text('Clip Finder'));
    await tester.pumpAndSettle();

    // clips.update echoes the updated document, as the engine does.
    final updatedClips = _fakeClipDocument();
    ((updatedClips['candidates'] as List).first as Map)['framing_style'] =
        'preserve';
    gateway.responses['clips.update'] = {'clips': updatedClips};

    // The override lives on the clip card, so one clip can differ from the
    // project without changing the project.
    await tester.tap(find.byTooltip('Framing for this clip only'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Preserve Full Frame'));
    await tester.pumpAndSettle();

    final overrideIndex = gateway.methodsCalled.indexOf('clips.update');
    expect(overrideIndex, isNot(-1));
    final updates = gateway.paramsByCall[overrideIndex]!['updates'] as List;
    expect((updates.single as Map)['framing_style'], 'preserve');

    await tester.tap(find.byTooltip('Render this clip to 1080x1920'));
    await tester.pumpAndSettle();
    final params =
        gateway.paramsByCall[gateway.methodsCalled.indexOf('render.start')]!;
    expect((params['options'] as Map)['reframe'], 'preserve');
  });

  testWidgets('a saved framing choice is shown and is what gets rendered', (
    tester,
  ) async {
    final gateway = FakeGateway();
    await _pumpProjectDetail(
      tester,
      gateway: gateway,
      projectFraming: {'style': 'preserve', 'content_preset': 'two_person'},
    );

    await tester.tap(find.text('Auto Edit'));
    await tester.pumpAndSettle();

    // The saved choice, not the default, is displayed.
    expect(find.text('Preserve Full Frame'), findsOneWidget);
    expect(find.text('Two-person conversation'), findsOneWidget);

    await tester.tap(find.text('Clip Finder'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Render this clip to 1080x1920'));
    await tester.pumpAndSettle();

    final params =
        gateway.paramsByCall[gateway.methodsCalled.indexOf('render.start')]!;
    final options = params['options'] as Map;
    expect(options['reframe'], 'preserve');
    expect(options['content_preset'], 'two_person');
  });

  testWidgets('changing the framing style is persisted on the project', (
    tester,
  ) async {
    final gateway = FakeGateway();
    await _pumpProjectDetail(
      tester,
      gateway: gateway,
      projectFraming: {'style': 'preserve', 'content_preset': 'two_person'},
    );
    gateway.responses['projects.update'] = {
      'project': {
        ..._fakeProjectWithTranscript(),
        'framing': {'style': 'fullscreen', 'content_preset': 'two_person'},
      },
    };

    await tester.tap(find.text('Auto Edit'));
    await tester.pumpAndSettle();

    await tester.tap(find.text('Preserve Full Frame'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Fullscreen Crop').last);
    await tester.pumpAndSettle();

    final index = gateway.methodsCalled.indexOf('projects.update');
    expect(index, isNot(-1));
    expect(gateway.paramsByCall[index]!['id'], 'p1');
    expect(gateway.paramsByCall[index]!['updates']['framing'], {
      'style': 'fullscreen',
      'content_preset': 'two_person',
    });
    // And the UI reflects the saved value without a reload.
    expect(find.text('Fullscreen Crop'), findsOneWidget);
  });

  testWidgets('a QC failure is surfaced, not hidden', (tester) async {
    final failed = fakeRenderJson()
      ..['qc'] = {
        'passed': false,
        'summary': '1080x1920, 8.0s, 2929 KB, black frames',
        'issues': [
          {'check': 'black_frames', 'detail': '62% of the render is black'},
        ],
      };
    final gateway = FakeGateway();
    await _pumpProjectDetail(
      tester,
      gateway: gateway,
      renderResponse: {
        'renders': [failed],
      },
    );

    await tester.tap(find.text('Auto Edit'));
    await tester.pumpAndSettle();

    expect(find.textContaining('black frames'), findsWidgets);
    expect(
      find.textContaining('! black_frames: 62% of the render is black'),
      findsOneWidget,
    );
  });

  testWidgets('the render button on a clip card starts a render', (
    tester,
  ) async {
    final gateway = FakeGateway();
    await _pumpProjectDetail(tester, gateway: gateway);

    await tester.tap(find.text('Clip Finder'));
    await tester.pumpAndSettle();

    final renderButton = find.byTooltip('Render this clip to 1080x1920');
    expect(renderButton, findsOneWidget);
    await tester.tap(renderButton);
    await tester.pumpAndSettle();

    expect(gateway.methodsCalled, contains('render.start'));
    final index = gateway.methodsCalled.indexOf('render.start');
    final params = gateway.paramsByCall[index]!;
    expect(params['clip_id'], 'c001');
    // Smart Auto is the default framing style, sent as the engine's token.
    expect((params['options'] as Map)['reframe'], 'smart');
    expect((params['options'] as Map)['content_preset'], 'general');
  });

  testWidgets('a missing face tracker is reported honestly', (tester) async {
    final gateway = FakeGateway();
    await _pumpProjectDetail(
      tester,
      gateway: gateway,
      visionResponse: {
        'import_ok': true,
        'import_error': null,
        'opencv_version': '4.14.0',
        'model_file': 'face_detection_yunet_2023mar.onnx',
        'licence': 'MIT',
        'expected_size_bytes': 232589,
        'model_present': false,
        'model_size_bytes': null,
        'size_matches': false,
        'sha256_verified': false,
        'install_hint': 'pip install -r engine/requirements-vision.txt',
      },
    );

    await tester.tap(find.text('Auto Edit'));
    await tester.pumpAndSettle();

    expect(find.textContaining('not downloaded yet'), findsOneWidget);
    expect(find.textContaining('Face tracking ready'), findsNothing);
  });
}

// --------------------------------------------------------------- Phase 5 UI
Map<String, dynamic> _fakeProjectWithMedia() => {
  'id': 'p1',
  'name': 'Interview Source',
  'status': 'ready',
  'notes': '',
  'created_at': '2026-10-04T00:00:00.000000Z',
  'updated_at': '2026-10-05T00:00:00.000000Z',
  'source_media': {
    'filename': 'source.mp4',
    'path': r'C:\fake\source.mp4',
    'copied': true,
    'size_bytes': 5_000_000,
    'duration_s': 120.0,
    'video': {'width': 1920, 'height': 1080},
    'has_audio': true,
  },
  'transcript': {'status': 'ready', 'segment_count': 12},
  'clips': {'status': 'ready'},
};

Future<AppState> _pumpWithState(
  WidgetTester tester,
  FakeGateway gateway, {
  required Widget home,
}) async {
  // The Phase 5 pages are long, scrolling documents. A tall test surface
  // lets the assertions see the whole page without scrolling gymnastics.
  tester.view.physicalSize = const Size(1500, 4000);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(() {
    tester.view.resetPhysicalSize();
    tester.view.resetDevicePixelRatio();
  });
  final state = _readyState(gateway);
  await tester.pumpWidget(
    ChangeNotifierProvider<AppState>.value(
      value: state,
      child: MaterialApp(home: home),
    ),
  );
  await tester.pumpAndSettle();
  addTearDown(() async {
    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
  });
  return state;
}

void phase5Tests() {
  testWidgets('editor page lists projects that can be edited', (tester) async {
    final gateway = FakeGateway();
    gateway.responses['projects.list'] = {
      'projects': [_fakeProjectWithMedia()],
    };
    await _pumpWithState(tester, gateway, home: const EditorPage());

    expect(find.text('Editor'), findsOneWidget);
    expect(find.text('Interview Source'), findsOneWidget);
    expect(find.textContaining('no edit yet'), findsOneWidget);
  });

  testWidgets('editor page refuses projects without media', (tester) async {
    final gateway = FakeGateway();
    gateway.responses['projects.list'] = {
      'projects': [
        {
          'id': 'p2',
          'name': 'Empty Project',
          'status': 'created',
          'notes': '',
          'created_at': '2026-10-04T00:00:00.000000Z',
          'updated_at': '2026-10-04T00:00:00.000000Z',
        },
      ],
    };
    await _pumpWithState(tester, gateway, home: const EditorPage());

    expect(find.text('Empty Project'), findsOneWidget);
    expect(
      find.textContaining('import a video before editing'),
      findsOneWidget,
    );
  });

  testWidgets('editor shows the timeline, crop, gain and overlay controls', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['edit.get'] = {'edl': fakeEdlJson()};
    gateway.responses['renders.list'] = {'renders': <dynamic>[]};
    await _pumpWithState(
      tester,
      gateway,
      home: const EditorWorkspacePage(projectId: 'p1'),
    );

    expect(find.textContaining('1 of 2 segments'), findsOneWidget);
    expect(find.textContaining('4.0s'), findsWidgets);
    expect(find.text('s001 · 0:00 - 0:04'), findsOneWidget);
    expect(
      find.text('Audio gain'),
      findsNWidgets(2),
      reason: 'one gain slider per segment',
    );
    expect(find.text('-6.0 dB'), findsOneWidget);
    expect(find.text('"HOOK" · 72px at (120, 180)'), findsOneWidget);
    expect(find.text('not reviewed'), findsOneWidget);
    expect(find.text('The timeline is empty'), findsNothing);
  });

  testWidgets('disabling a segment sends the enabled operation', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['edit.get'] = {'edl': fakeEdlJson()};
    gateway.responses['edit.apply'] = {'edl': fakeEdlJson()};
    gateway.responses['review.get'] = {
      'review': fakeReviewJson(status: 'not_reviewed'),
    };
    gateway.responses['renders.list'] = {'renders': <dynamic>[]};
    await _pumpWithState(
      tester,
      gateway,
      home: const EditorWorkspacePage(projectId: 'p1'),
    );

    await tester.tap(find.byType(Switch).first);
    await tester.pumpAndSettle();

    final index = gateway.methodsCalled.indexOf('edit.apply');
    expect(index, isNot(-1));
    final operations =
        gateway.paramsByCall[index]!['operations'] as List<dynamic>;
    expect((operations.first as Map)['op'], 'enabled');
  });

  testWidgets('render edit starts the edit_render job', (tester) async {
    final gateway = FakeGateway();
    gateway.responses['edit.get'] = {'edl': fakeEdlJson()};
    gateway.responses['renders.list'] = {'renders': <dynamic>[]};
    gateway.responses['jobs.list'] = {'jobs': <dynamic>[]};
    await _pumpWithState(
      tester,
      gateway,
      home: const EditorWorkspacePage(projectId: 'p1'),
    );

    await tester.tap(find.text('Render edit'));
    await tester.pumpAndSettle();

    final index = gateway.methodsCalled.indexOf('edit.render.start');
    expect(index, isNot(-1));
    expect(gateway.paramsByCall[index], {'project_id': 'p1'});
  });

  testWidgets('review shows the render, the cut and honest compliance', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['edit.get'] = {'edl': fakeEdlJson()};
    gateway.responses['review.get'] = {'review': fakeReviewJson()};
    gateway.responses['renders.list'] = {
      'renders': [fakeEditorRenderJson()],
    };
    gateway.responses['transcript.get'] = {
      'transcript': {
        'status': 'ready',
        'language': 'en',
        'duration_s': 120.0,
        'segments': [
          {
            'id': 0,
            'start': 0.0,
            'end': 4.0,
            'text': 'here is the hook',
            'words': <dynamic>[],
          },
        ],
      },
    };
    gateway.responses['media.thumbnail'] = {
      'thumbnail': {
        'path': r'C:\fake\workspace\cache\thumbs\a.jpg',
        'at_s': 2.0,
        'width': 540,
      },
    };
    await _pumpWithState(
      tester,
      gateway,
      home: const ReviewWorkspacePage(projectId: 'p1'),
    );

    expect(find.text('e-20261005120000.mp4'), findsOneWidget);
    expect(find.textContaining('1080x1920, 4.0s'), findsOneWidget);
    expect(find.text('Status: not_evaluated'), findsOneWidget);
    expect(find.textContaining('Compliance is not evaluated'), findsOneWidget);
    expect(find.textContaining('here is the hook'), findsOneWidget);
    expect(find.textContaining('Current: approved by casey'), findsOneWidget);
    // A real preview frame was requested from the engine.
    expect(gateway.methodsCalled.contains('media.thumbnail'), isTrue);
  });

  testWidgets('review refuses to decide without a reviewer', (tester) async {
    final gateway = FakeGateway();
    gateway.responses['edit.get'] = {'edl': fakeEdlJson()};
    gateway.responses['review.get'] = {'review': fakeReviewJson()};
    gateway.responses['renders.list'] = {'renders': <dynamic>[]};
    await _pumpWithState(
      tester,
      gateway,
      home: const ReviewWorkspacePage(projectId: 'p1'),
    );

    await tester.tap(find.text('Approve'));
    await tester.pumpAndSettle();

    expect(gateway.methodsCalled.contains('review.decide'), isFalse);
    expect(find.textContaining('Enter who is reviewing'), findsOneWidget);
  });

  testWidgets('review sends approve with reviewer and note', (tester) async {
    final gateway = FakeGateway();
    gateway.responses['edit.get'] = {'edl': fakeEdlJson()};
    gateway.responses['review.get'] = {'review': fakeReviewJson()};
    gateway.responses['review.decide'] = {'edl': fakeEdlJson()};
    gateway.responses['renders.list'] = {'renders': <dynamic>[]};
    await _pumpWithState(
      tester,
      gateway,
      home: const ReviewWorkspacePage(projectId: 'p1'),
    );

    await tester.enterText(find.widgetWithText(TextField, 'Reviewer'), 'casey');
    await tester.enterText(
      find.widgetWithText(TextField, 'Note'),
      'checked it',
    );
    await tester.tap(find.text('Send back'));
    await tester.pumpAndSettle();

    final index = gateway.methodsCalled.indexOf('review.decide');
    expect(index, isNot(-1));
    final params = gateway.paramsByCall[index]!;
    expect(params['decision'], 'sent_back');
    expect(params['reviewer'], 'casey');
    expect(params['note'], 'checked it');
  });
}

// --------------------------------------------------------------- Phase 7 UI
void phase7Tests() {
  testWidgets('campaigns page opens as a real page with empty state', (
    tester,
  ) async {
    final gateway = FakeGateway();
    await _pumpShell(tester, gateway: gateway);

    await tester.tap(find.byTooltip('Publish'));
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(ChoiceChip, 'Campaigns'));
    await tester.pumpAndSettle();

    expect(find.widgetWithText(ChoiceChip, 'Campaigns'), findsOneWidget);
    expect(find.text('No campaigns yet'), findsOneWidget);
    expect(gateway.methodsCalled.contains('campaign.list'), isTrue);
  });

  testWidgets('campaigns page lists campaigns with authorization chips', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['campaign.list'] = {
      'campaigns': [fakeCampaignJson()],
    };
    await _pumpShell(tester, gateway: gateway);

    await tester.tap(find.byTooltip('Publish'));
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(ChoiceChip, 'Campaigns'));
    await tester.pumpAndSettle();

    expect(find.text('Product Shorts'), findsOneWidget);
    // The tile subtitle summarises platform, durations and attachment count.
    expect(find.textContaining('15s/30s'), findsOneWidget);
    // The authorization chip and hashtags live inside the collapsed tile.
    await tester.tap(find.text('Product Shorts'));
    await tester.pumpAndSettle();
    expect(find.text('OWN footage'), findsOneWidget);
    expect(find.text('#fyp'), findsOneWidget);
    expect(find.text('Captions required'), findsOneWidget);
  });

  testWidgets('new campaign sheet sends campaign.create', (tester) async {
    final gateway = FakeGateway();
    gateway.responses['campaign.create'] = {'campaign': fakeCampaignJson()};
    await _pumpShell(tester, gateway: gateway);
    // The campaign form is taller than the default 800x600 test surface.
    tester.view.physicalSize = const Size(800, 1600);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() {
      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });

    await tester.tap(find.byTooltip('Publish'));
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(ChoiceChip, 'Campaigns'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('New campaign'));
    await tester.pumpAndSettle();

    await tester.enterText(
      find.widgetWithText(TextField, 'Name'),
      'Launch Teaser',
    );
    // The Save button sits at the bottom of the scrollable sheet.
    await tester.ensureVisible(find.text('Save campaign'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Save campaign'));
    await tester.pumpAndSettle();

    final index = gateway.methodsCalled.indexOf('campaign.create');
    expect(index, isNot(-1));
    final params = gateway.paramsByCall[index]!;
    expect(params['name'], 'Launch Teaser');
    expect(params['authorization'], 'unknown');
  });

  testWidgets('create campaign surfaces engine validation errors', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.errors['campaign.create'] = const RpcError(
      'VALIDATION',
      'durations must be between 1 and 600',
    );
    await _pumpShell(tester, gateway: gateway);
    // Same tall surface as the sheet-save test above.
    tester.view.physicalSize = const Size(800, 1600);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() {
      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });

    await tester.tap(find.byTooltip('Publish'));
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(ChoiceChip, 'Campaigns'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('New campaign'));
    await tester.pumpAndSettle();
    await tester.enterText(find.widgetWithText(TextField, 'Name'), 'Broken');
    await tester.ensureVisible(find.text('Save campaign'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Save campaign'));
    await tester.pumpAndSettle();

    expect(
      find.textContaining('durations must be between 1 and 600'),
      findsOneWidget,
    );
  });

  testWidgets('review shows the compliance verdict and check list', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['edit.get'] = {'edl': fakeEdlJson()};
    gateway.responses['review.get'] = {
      'review': fakeReviewJson(
        compliance: {
          'status': 'warning',
          'detail':
              'Verdict warning: 7 pass, 1 warning, 0 human review, 0 fail.',
          'publish_ready': true,
          'override': null,
        },
      ),
    };
    gateway.responses['renders.list'] = {
      'renders': [fakeEditorRenderJson()],
    };
    gateway.responses['compliance.get'] = {
      'compliance': fakeComplianceJson(verdict: 'warning', publishReady: true),
    };
    await _pumpWithState(
      tester,
      gateway,
      home: const ReviewWorkspacePage(projectId: 'p1'),
    );

    expect(find.text('Status: warning'), findsOneWidget);
    expect(find.textContaining('Campaign: Product Shorts'), findsOneWidget);
    expect(find.textContaining('resolution: 1080x1920'), findsOneWidget);
    expect(find.textContaining('Publish ready: YES'), findsOneWidget);
    expect(gateway.methodsCalled.contains('compliance.get'), isTrue);
  });

  testWidgets('run compliance button calls compliance.run', (tester) async {
    final gateway = FakeGateway();
    gateway.responses['edit.get'] = {'edl': fakeEdlJson()};
    gateway.responses['review.get'] = {'review': fakeReviewJson()};
    gateway.responses['renders.list'] = {'renders': <dynamic>[]};
    gateway.responses['compliance.get'] = {
      'compliance': fakeComplianceJson(
        checks: [
          {
            'name': 'render_present',
            'status': 'fail',
            'detail': 'No rendered edit found for this project.',
          },
        ],
      ),
    };
    // A re-run must return a REAL evaluation, not an empty payload.
    gateway.responses['compliance.run'] = {
      'compliance': fakeComplianceJson(
        verdict: 'failed',
        publishReady: false,
        checks: [
          {
            'name': 'render_present',
            'status': 'fail',
            'detail': 're-run still finds no rendered edit',
          },
        ],
      ),
    };
    await _pumpWithState(
      tester,
      gateway,
      home: const ReviewWorkspacePage(projectId: 'p1'),
    );

    await tester.tap(find.byTooltip('Run compliance check now'));
    await tester.pumpAndSettle();

    final index = gateway.methodsCalled.indexOf('compliance.run');
    expect(index, isNot(-1));
    expect(gateway.paramsByCall[index], {'project_id': 'p1'});
    // The re-run's failed check must be visible, never hidden.
    expect(
      find.textContaining(
        'render_present: re-run still finds no rendered edit',
      ),
      findsOneWidget,
    );
  });

  testWidgets('override refuses to run without a named author', (tester) async {
    final gateway = FakeGateway();
    gateway.responses['edit.get'] = {'edl': fakeEdlJson()};
    // The override menu is only enabled once compliance has been evaluated.
    gateway.responses['review.get'] = {
      'review': fakeReviewJson(
        compliance: {
          'status': 'failed',
          'detail': 'Verdict failed.',
          'publish_ready': false,
          'override': null,
        },
      ),
    };
    gateway.responses['renders.list'] = {'renders': <dynamic>[]};
    gateway.responses['compliance.get'] = {
      'compliance': fakeComplianceJson(verdict: 'failed', publishReady: false),
    };
    await _pumpWithState(
      tester,
      gateway,
      home: const ReviewWorkspacePage(projectId: 'p1'),
    );

    await tester.tap(find.byIcon(Icons.gavel_outlined));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Allow publishing'));
    await tester.pumpAndSettle();

    // No reviewer entered: the engine must never be asked to record an
    // anonymous override.
    expect(gateway.methodsCalled.contains('compliance.override'), isFalse);
    expect(find.textContaining('Enter who is overriding'), findsOneWidget);
  });

  testWidgets('override sends decision, author and reason to the engine', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['edit.get'] = {'edl': fakeEdlJson()};
    gateway.responses['review.get'] = {
      'review': fakeReviewJson(
        compliance: {
          'status': 'failed',
          'detail': 'Verdict failed.',
          'publish_ready': false,
          'override': null,
        },
      ),
    };
    gateway.responses['renders.list'] = {'renders': <dynamic>[]};
    gateway.responses['compliance.get'] = {
      'compliance': fakeComplianceJson(verdict: 'failed', publishReady: false),
    };
    // The engine rejects an empty reason; the UI must surface that error.
    gateway.errors['compliance.override'] = const RpcError(
      'VALIDATION',
      'reason must not be empty',
    );
    await _pumpWithState(
      tester,
      gateway,
      home: const ReviewWorkspacePage(projectId: 'p1'),
    );

    await tester.enterText(find.widgetWithText(TextField, 'Reviewer'), 'casey');
    await tester.tap(find.byIcon(Icons.gavel_outlined));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Allow publishing'));
    await tester.pumpAndSettle();
    await tester.enterText(
      find.widgetWithText(TextField, 'Reason'),
      'rights confirmed with the licensor',
    );
    await tester.tap(find.text('Record override'));
    await tester.pumpAndSettle();

    final index = gateway.methodsCalled.indexOf('compliance.override');
    expect(index, isNot(-1));
    expect(gateway.paramsByCall[index], {
      'project_id': 'p1',
      'decision': 'allow_publish',
      'author': 'casey',
      'reason': 'rights confirmed with the licensor',
    });
    // The engine's rejection is shown, not swallowed.
    expect(find.textContaining('reason must not be empty'), findsOneWidget);
  });
}

// --------------------------------------------------------------- Phase 8 UI
void phase8Tests() {
  testWidgets('publishing page opens showing a not-connected empty state', (
    tester,
  ) async {
    final gateway = FakeGateway();
    // A client exists on this machine but no grant has been made yet: this is
    // the state that must offer Connect.
    gateway.responses['youtube.status'] = {
      'status': 'none',
      'scope': '',
      'detail': '',
      'configured': true,
    };
    await _pumpShell(tester, gateway: gateway);

    await tester.tap(find.byIcon(Icons.publish_outlined));
    await tester.pumpAndSettle();

    expect(find.text('Publishing'), findsOneWidget);
    // The InfoCard header and the empty state both state the truth.
    expect(find.text('Not connected'), findsWidgets);
    expect(find.text('Connect'), findsOneWidget);
    // The picker/queue must not be reachable without a real connection.
    expect(find.text('Publish a render'), findsNothing);
    expect(find.text('Publish queue'), findsNothing);
    expect(gateway.methodsCalled.contains('youtube.status'), isTrue);
  });

  testWidgets(
    'without an OAuth client the page asks for one, never a dead Connect',
    (tester) async {
      final gateway = FakeGateway();
      // The shipped default: no client secret anywhere on this machine.
      gateway.responses['youtube.status'] = {
        'status': 'none',
        'scope': '',
        'detail': 'No YouTube OAuth client is configured yet.',
        'configured': false,
      };
      await _pumpShell(tester, gateway: gateway);

      await tester.tap(find.byIcon(Icons.publish_outlined));
      await tester.pumpAndSettle();

      expect(find.text('Add client'), findsOneWidget);
      // Connect cannot work without a client, so it must not be offered.
      expect(find.text('Connect'), findsNothing);
      expect(find.text('Publish a render'), findsNothing);
    },
  );

  testWidgets('connect button calls youtube.connect.start', (tester) async {
    final gateway = FakeGateway();
    gateway.responses['youtube.status'] = {
      'status': 'none',
      'scope': '',
      'detail': '',
      'configured': true,
    };
    await _pumpShell(tester, gateway: gateway);
    tester.view.physicalSize = const Size(1500, 1200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() {
      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });

    await tester.tap(find.byIcon(Icons.publish_outlined));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Connect'));
    await tester.pumpAndSettle();

    final index = gateway.methodsCalled.indexOf('youtube.connect.start');
    expect(index, isNot(-1));
    expect(gateway.paramsByCall[index], <String, dynamic>{});
  });

  testWidgets(
    'connected page shows picker, queue, disconnect, and honest badge',
    (tester) async {
      final gateway = FakeGateway();
      gateway.responses['youtube.status'] = {
        'status': 'connected',
        'scope': 'https://www.googleapis.com/auth/youtube.upload openid email profile',
        'detail': '',
        'account_email': 'me@example.com',
        'configured': true,
        'channel_id': 'chan-1',
        'channel_title': 'Kitchen Takes',
      };
      gateway.responses['renders.list'] = {
        'renders': [fakePublishRenderJson()],
      };
      // A project is needed for the render picker to appear.
      await _pumpShell(
        tester,
        gateway: gateway,
        projects: [_fakeProjectWithMedia()],
      );

      await tester.tap(find.byIcon(Icons.publish_outlined));
      await tester.pumpAndSettle();

      expect(find.text('Connected'), findsOneWidget);
      expect(find.text('me@example.com'), findsNothing);
      expect(find.text('Disconnect'), findsOneWidget);
      expect(find.text('Publish a render'), findsOneWidget);
      // The page lists connection, autopost, picker, publication history and
      // queue in order; the lower cards are below the fold at the test surface,
      // so scroll to them.
      await tester.scrollUntilVisible(
        find.text('Publication history'),
        300.0,
        scrollable: find.byType(Scrollable).last,
      );
      expect(
        find.textContaining('Nothing published from this project yet'),
        findsOneWidget,
      );
      await tester.scrollUntilVisible(
        find.text('Publish queue'),
        300.0,
        scrollable: find.byType(Scrollable).last,
      );
      expect(find.text('Publish queue'), findsOneWidget);
      expect(find.textContaining('No upload jobs yet'), findsOneWidget);

      // Scroll back to the picker (cards above the fold are disposed once they
      // leave the cache extent), then choose the completed render.
      await tester.scrollUntilVisible(
        find.text('Publish a render'),
        -300.0,
        scrollable: find.byType(Scrollable).last,
      );
      // The render picker offers the completed render; open the dropdown menu
      // and pick the entry.
      await tester.tap(find.byType(DropdownButtonFormField<String>));
      await tester.pumpAndSettle();
      await tester.tap(find.textContaining('r-20261005120000.mp4').last);
      await tester.pumpAndSettle();
      expect(find.text('Publish to YouTube'), findsOneWidget);

      await tester.tap(find.text('Publish to YouTube'));
      await tester.pumpAndSettle();
      // The dialog opens with the metadata form.
      expect(
        find.widgetWithText(TextField, 'Title (required, max 100 chars)'),
        findsOneWidget,
      );
      expect(find.text('Publish'), findsOneWidget);
    },
  );

  testWidgets('publish flow sends render id and metadata to publish.start', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['youtube.status'] = {
      'status': 'connected',
      'scope': '',
      'detail': '',
      'configured': true,
    };
    gateway.responses['renders.list'] = {
      'renders': [fakePublishRenderJson()],
    };
    await _pumpShell(
      tester,
      gateway: gateway,
      projects: [_fakeProjectWithMedia()],
    );

    await tester.tap(find.byIcon(Icons.publish_outlined));
    await tester.pumpAndSettle();
    await tester.tap(find.byType(DropdownButtonFormField<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.textContaining('r-20261005120000.mp4').last);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Publish to YouTube'));
    await tester.pumpAndSettle();

    await tester.enterText(
      find.widgetWithText(TextField, 'Title (required, max 100 chars)'),
      'First sandbox upload',
    );
    await tester.enterText(
      find.widgetWithText(TextField, 'Description (max 5000 chars)'),
      'recorded end to end',
    );
    await tester.tap(find.text('Publish'));
    await tester.pumpAndSettle();

    final index = gateway.methodsCalled.indexOf('publish.start');
    expect(index, isNot(-1));
    final params = gateway.paramsByCall[index]!;
    expect(params['project_id'], 'p1');
    expect(params['render_id'], 'r-20261005120000.mp4');
    final metadata = params['metadata'] as Map<String, dynamic>;
    expect(metadata['title'], 'First sandbox upload');
    expect(metadata['description'], 'recorded end to end');
    expect(metadata['privacyStatus'], 'private');
    expect(metadata['selfDeclaredMadeForKids'], false);
    // The dialog closed and the picker reset, ready for the next upload.
    expect(find.byType(AlertDialog), findsNothing);
  });
}

// --------------------------------------------------------------- Phase 9 UI
Map<String, dynamic> fakeAutopostStatusJson({
  bool enabled = false,
  String mode = 'safe',
  List<Map<String, dynamic>>? candidates,
}) => {
  'autopost': {
    'config': {
      'schema_version': 1,
      'enabled': enabled,
      'mode': mode,
      'full_mode_confirmed_at': mode == 'full' ? '2026-10-07T00:00:00Z' : null,
      'limits': {
        'max_posts_per_day': 3,
        'min_interval_minutes': 60,
        'max_retries_per_candidate': 2,
      },
      'enrollments': <String, dynamic>{},
      'history': <dynamic>[],
    },
    'youtube_status': 'connected',
    'candidates':
        candidates ??
        [
          {
            'project_id': 'p1',
            'render_id': 'r-20261005120000.mp4',
            'eligible': false,
            'blocked_by': ['compliance_not_publish_ready'],
            'output_path': r'C:\fake\workspace\output\p1\x.mp4',
            'metadata': {'title': 'T'},
          },
        ],
  },
};

void phase9Tests() {
  testWidgets('autopost card ships OFF in safe mode with honest blockers', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['autopost.status'] = fakeAutopostStatusJson();
    await _pumpShell(tester, gateway: gateway);

    await tester.tap(find.byIcon(Icons.publish_outlined));
    await tester.pumpAndSettle();

    expect(find.text('Automatic posting'), findsOneWidget);
    final toggle = find.byKey(const Key('autopostToggle'));
    expect(toggle, findsOneWidget);
    expect(tester.widget<Switch>(toggle).value, isFalse);
    // The enrolled candidate's real interlock blocker is shown.
    expect(find.textContaining('Compliance not publish-ready'), findsOneWidget);
    expect(gateway.methodsCalled.contains('autopost.status'), isTrue);
  });

  testWidgets('toggling autopost on sends enabled=true to autopost.configure', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['autopost.status'] = fakeAutopostStatusJson();
    await _pumpShell(tester, gateway: gateway);

    await tester.tap(find.byIcon(Icons.publish_outlined));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('autopostToggle')));
    await tester.pumpAndSettle();

    final index = gateway.methodsCalled.indexOf('autopost.configure');
    expect(index, isNot(-1));
    expect(gateway.paramsByCall[index], {
      'updates': {'enabled': true},
    });
  });

  testWidgets('full mode asks for explicit confirmation before configure', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['autopost.status'] = fakeAutopostStatusJson(
      enabled: true,
    );
    await _pumpShell(tester, gateway: gateway);

    await tester.tap(find.byIcon(Icons.publish_outlined));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Full'));
    await tester.pumpAndSettle();

    // The confirmation dialog explains unattended posting.
    expect(find.text('Enable full automation?'), findsOneWidget);
    expect(gateway.methodsCalled.contains('autopost.configure'), isFalse);

    await tester.tap(find.byKey(const Key('autopostFullConfirm')));
    await tester.pumpAndSettle();

    final index = gateway.methodsCalled.indexOf('autopost.configure');
    expect(index, isNot(-1));
    expect(gateway.paramsByCall[index], {
      'updates': {'mode': 'full', 'confirm_full': true},
    });
  });

  testWidgets('run pass calls autopost.run; semi mode shows Confirm buttons', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['autopost.status'] = fakeAutopostStatusJson(
      enabled: true,
      mode: 'semi',
    );
    await _pumpShell(tester, gateway: gateway);

    await tester.tap(find.byIcon(Icons.publish_outlined));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('autopostRunButton')));
    await tester.pumpAndSettle();

    expect(gateway.methodsCalled.contains('autopost.run'), isTrue);
  });

  testWidgets('autopost.configure surfaces engine validation errors', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['autopost.status'] = fakeAutopostStatusJson(
      enabled: true,
    );
    gateway.errors['autopost.configure'] = const RpcError(
      'MODE_CONFIRMATION_MISSING',
      'full mode was never confirmed; re-confirm before enabling',
    );
    await _pumpShell(tester, gateway: gateway);

    await tester.tap(find.byIcon(Icons.publish_outlined));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('autopostToggle')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('autopostToggle')));
    await tester.pumpAndSettle();

    expect(find.textContaining('MODE_CONFIRMATION_MISSING'), findsOneWidget);
  });
}

// ============================== Phase 10: analytics ==========================

Map<String, dynamic> fakeAnalyticsEmptyJson() => const {
  'analytics': {
    'generated_at': '2026-10-16T12:00:00Z',
    'processing': {},
    'queue': {},
    'publishing': {},
    'campaigns': {},
    'storage': {},
  },
};

Map<String, dynamic> fakeAnalyticsFullJson() => {
  'analytics': {
    'generated_at': '2026-10-16T12:00:00Z',
    'processing': {
      'projects': 3,
      'sources_imported': 4,
      'transcripts_ready': 2,
      'clip_documents': 1,
      'renders_completed': 5,
      'renders_failed': 1,
      'review_approved': 2,
      'review_other': 1,
    },
    'queue': {
      'jobs_by_status': {'completed': 6, 'failed': 1},
      'total_media_seconds': 128.5,
      'total_work_seconds': 41.2,
      'throughput_x': 3.12,
      'fastest_job_x': 3.47,
    },
    'publishing': {'published_total': 2, 'publish_failed': 0},
    'campaigns': {'profiles': 1, 'attached_projects': 2},
    'storage': {
      'data_root': r'C:\fake\workspace',
      'total_bytes': 1024 * 1024 * 42,
      'disk_free_bytes': 1024 * 1024 * 1024,
      'per_dir': [
        {'name': 'sources', 'bytes': 4096, 'files': 2},
        {'name': 'output', 'bytes': 2048, 'files': 1},
      ],
    },
  },
};

void phase10Tests() {
  testWidgets('analytics page renders real derived counts', (tester) async {
    final gateway = FakeGateway();
    gateway.responses['analytics.get'] = fakeAnalyticsFullJson();
    await _pumpShell(tester, gateway: gateway);

    await tester.tap(find.byIcon(Icons.insights_outlined));
    await tester.pumpAndSettle();

    expect(find.text('3'), findsOneWidget); // projects card value
    expect(find.text('Projects'), findsOneWidget);
    expect(find.text('Sources imported'), findsOneWidget);
    expect(find.text('Transcripts ready'), findsOneWidget);
    expect(find.text('5'), findsOneWidget); // renders completed
    // Throughput is a measurement, and it is labelled as one.
    expect(find.textContaining('3.12x'), findsOneWidget);
    expect(find.textContaining('fastest job'), findsOneWidget);
    // Storage rows exist with real per-dir data.
    expect(find.text('sources'), findsOneWidget);
    expect(find.text('output'), findsOneWidget);
  });

  testWidgets('analytics shows honest not-measured state without data', (
    tester,
  ) async {
    final gateway = FakeGateway();
    final body = fakeAnalyticsFullJson()['analytics'] as Map<String, dynamic>;
    body['queue'] = <String, dynamic>{}; // nothing measured yet
    gateway.responses['analytics.get'] = {'analytics': body};
    await _pumpShell(tester, gateway: gateway);

    await tester.tap(find.byIcon(Icons.insights_outlined));
    await tester.pumpAndSettle();

    expect(find.textContaining('not measured yet'), findsWidgets);
  });

  testWidgets(
    'analytics RPC failure is surfaced via AppState, never invented',
    (tester) async {
      final gateway = FakeGateway();
      gateway.errors['analytics.get'] = const RpcError(
        'INTERNAL_ERROR',
        'boom',
      );
      final state = await _pumpShell(tester, gateway: gateway);

      await tester.tap(find.byIcon(Icons.insights_outlined));
      await tester.pumpAndSettle();

      // The failure lands in AppState (never a fake zero), and the page shows
      // its honest no-report state.
      expect(state.lastError, isNotNull);
      expect(state.lastError!, contains('boom'));
      expect(state.analyticsReport, isNull);
    },
  );

  testWidgets('refresh button re-calls analytics.get', (tester) async {
    final gateway = FakeGateway();
    gateway.responses['analytics.get'] = fakeAnalyticsFullJson();
    await _pumpShell(tester, gateway: gateway);

    await tester.tap(find.byIcon(Icons.insights_outlined));
    await tester.pumpAndSettle();
    final countBefore = gateway.methodsCalled
        .where((m) => m == 'analytics.get')
        .length;
    await tester.tap(
      find.byTooltip('Recompute from the current workspace state'),
    );
    await tester.pumpAndSettle();

    expect(
      gateway.methodsCalled.where((m) => m == 'analytics.get').length,
      greaterThan(countBefore),
    );
  });
}

// ------------------------------------------------------ Milestone B (publishing)
Map<String, dynamic> fakePublicationJson({
  String state = 'SCHEDULED',
  String thumbnailState = 'failed',
  String? publishAt = '2099-01-01T10:00:00Z',
}) => {
  'id': 'pub-1',
  'project_id': 'p1',
  'render_id': 'r-20261005120000.mp4',
  'state': state,
  'title': 'Scheduled upload',
  'video_id': 'vid-1',
  'url': 'https://youtu.be/vid-1',
  'channel_title': 'Kitchen Takes',
  'thumbnail_state': thumbnailState,
  'publish_at': publishAt,
  'published_at': null,
  'review_status': 'approved',
  'attempt': 1,
  'error': null,
};

void milestoneBTests() {
  testWidgets('publishing page shows the ledger and can poll YouTube', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['youtube.status'] = {
      'status': 'connected',
      'scope': 'https://www.googleapis.com/auth/youtube.upload',
      'detail': '',
      'configured': true,
      'channel_id': 'chan-1',
      'channel_title': 'Kitchen Takes',
    };
    gateway.responses['renders.list'] = {
      'renders': [fakePublishRenderJson()],
    };
    gateway.responses['publish.list'] = {
      'items': [fakePublicationJson()],
    };
    await _pumpShell(
      tester,
      gateway: gateway,
      projects: [_fakeProjectWithMedia()],
    );
    await tester.tap(find.byIcon(Icons.publish_outlined));
    await tester.pumpAndSettle();

    await tester.scrollUntilVisible(
      find.text('Publication history'),
      300.0,
      scrollable: find.byType(Scrollable).last,
    );
    expect(find.text('Scheduled'), findsOneWidget);
    expect(find.textContaining('Scheduled for'), findsOneWidget);
    // The failure is shown with its code, and the thumbnail can be retried
    // without uploading the video again.
    expect(find.text('Thumbnail failed'), findsOneWidget);
    await tester.tap(find.text('Check status'));
    await tester.pumpAndSettle();
    expect(gateway.methodsCalled.contains('publish.poll'), isTrue);

    await tester.tap(find.text('Retry thumbnail'));
    await tester.pumpAndSettle();
    expect(gateway.methodsCalled.contains('publish.thumbnail'), isTrue);
  });

  testWidgets('metadata dialog sends category, language and the override', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['youtube.status'] = {
      'status': 'connected',
      'scope': '',
      'detail': '',
      'configured': true,
    };
    gateway.responses['renders.list'] = {
      'renders': [fakePublishRenderJson()],
    };
    await _pumpShell(
      tester,
      gateway: gateway,
      projects: [_fakeProjectWithMedia()],
    );
    await tester.tap(find.byIcon(Icons.publish_outlined));
    await tester.pumpAndSettle();
    await tester.tap(find.byType(DropdownButtonFormField<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.textContaining('r-20261005120000.mp4').last);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Publish to YouTube'));
    await tester.pumpAndSettle();

    // The category is preselected and visible rather than silently defaulted.
    expect(find.text('People & Blogs'), findsOneWidget);
    expect(find.text('Category (required by YouTube)'), findsOneWidget);
    expect(find.textContaining('Needs a broader Google scope'), findsOneWidget);

    await tester.enterText(
      find.widgetWithText(TextField, 'Title (required, max 100 chars)'),
      'Override upload',
    );
    await tester.tap(find.text('Publish'));
    await tester.pumpAndSettle();

    final index = gateway.methodsCalled.indexOf('publish.start');
    expect(index, isNot(-1));
    final params = gateway.paramsByCall[index]!;
    final metadata = params['metadata'] as Map<String, dynamic>;
    expect(metadata['categoryId'], '22');
    expect(metadata['defaultLanguage'], 'en');
    // No override unless the box was ticked.
    expect(params.containsKey('confirm_unapproved'), isFalse);
  });

  test(
    'publishToYouTube forwards the approval override and thumbnail',
    () async {
      final gateway = FakeGateway();
      final state = AppState(gateway: gateway);
      final error = await state.publishToYouTube(
        'p1',
        renderId: 'r-1',
        metadata: {'title': 'T', 'categoryId': '22'},
        thumbnailAssetId: 'a-1',
        confirmUnapproved: true,
      );
      expect(error, isNull);
      final index = gateway.methodsCalled.indexOf('publish.start');
      expect(index, isNot(-1));
      expect(gateway.paramsByCall[index]!['confirm_unapproved'], true);
      expect(gateway.paramsByCall[index]!['thumbnail_asset_id'], 'a-1');
    },
  );

  testWidgets('project Publishing tab lists real publication records', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['publish.list'] = {
      'items': [
        fakePublicationJson(state: 'PROCESSING', thumbnailState: 'none'),
      ],
    };
    await _pumpProjectDetail(tester, gateway: gateway);
    await tester.tap(find.text('Publishing'));
    await tester.pumpAndSettle();

    expect(find.text('Publications'), findsOneWidget);
    expect(find.text('YouTube processing'), findsOneWidget);
    expect(find.text('https://youtu.be/vid-1'), findsOneWidget);
    expect(gateway.methodsCalled.contains('publish.list'), isTrue);
  });
}

// ------------------------------------------------------ Milestone C (research)
void milestoneCTests() {
  Future<void> openResearch(WidgetTester tester, FakeGateway gateway) async {
    tester.view.physicalSize = const Size(1200, 2000);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() {
      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });
    gateway.responses['research.providers'] = fakeResearchProvidersJson();
    gateway.responses['research.get'] = {
      'research': fakeResearchDocJson(empty: true),
    };
    await _pumpShell(
      tester,
      gateway: gateway,
      projects: [_fakeProjectWithMedia()],
    );
    await tester.tap(find.byTooltip('Advanced & Experimental'));
    await tester.pumpAndSettle();
    // The advanced banner and provider card put the research tabs below the
    // first viewport; scroll to them like a user would.
    await tester.drag(find.byType(ListView).first, const Offset(0, -360));
    await tester.pumpAndSettle();
  }

  testWidgets('Content Research is a real page with honest empty states', (
    tester,
  ) async {
    final gateway = FakeGateway();
    await openResearch(tester, gateway);

    expect(find.text('Content Research'), findsWidgets);
    expect(find.text('Wikipedia (MediaWiki API)'), findsOneWidget);
    expect(find.text('Exa'), findsOneWidget);
    expect(
      find.textContaining('work without any provider', findRichText: true),
      findsOneWidget,
    );

    // The page scrolls; reveal the honest empty state.
    await tester.drag(find.byType(ListView).first, const Offset(0, -320));
    await tester.pumpAndSettle();
    expect(find.text('No searches yet'), findsOneWidget);

    // No fake rows: sources/evidence/reports are empty.
    await tester.drag(find.byType(ListView).first, const Offset(0, 800));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byKey(const Key('researchTabSources')));
    await tester.tap(find.byKey(const Key('researchTabSources')));
    await tester.pumpAndSettle();
    await tester.drag(find.byType(ListView).first, const Offset(0, -260));
    await tester.pumpAndSettle();
    expect(find.text('No sources saved'), findsOneWidget);
    await tester.drag(find.byType(ListView).first, const Offset(0, 800));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byKey(const Key('researchTabEvidence')));
    await tester.tap(find.byKey(const Key('researchTabEvidence')));
    await tester.pumpAndSettle();
    await tester.drag(find.byType(ListView).first, const Offset(0, -260));
    await tester.pumpAndSettle();
    expect(find.text('No evidence recorded'), findsOneWidget);

    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
  });

  testWidgets('a search calls the engine and shows only returned results', (
    tester,
  ) async {
    final gateway = FakeGateway();
    await openResearch(tester, gateway);
    gateway.responses['research.search'] = {'job': fakeResearchJobJson()};
    gateway.responses['research.get'] = {'research': fakeResearchDocJson()};

    await tester.drag(find.byType(ListView).first, const Offset(0, -360));
    await tester.pumpAndSettle();
    await tester.enterText(
      find.byKey(const Key('researchSearchField')),
      'battery recycling',
    );
    await tester.tap(find.byKey(const Key('researchSearchButton')));
    await tester.pumpAndSettle();

    final index = gateway.methodsCalled.indexOf('research.search');
    expect(index, isNot(-1));
    expect(gateway.paramsByCall[index]!['query'], 'battery recycling');
    expect(gateway.paramsByCall[index]!['capability'], 'web_search');
    await tester.drag(find.byType(ListView).first, const Offset(0, -420));
    await tester.pumpAndSettle();
    expect(find.text('Battery recycling'), findsWidgets);
    expect(find.text('Wikipedia'), findsWidgets);
    expect(find.textContaining('Published: unavailable'), findsOneWidget);

    await tester.tap(
      find.byKey(const Key('researchSave_https://en.wikipedia.org/?curid=42')),
    );
    await tester.pumpAndSettle();
    final saveIndex = gateway.methodsCalled.indexOf('research.source.add');
    expect(saveIndex, isNot(-1));
    final item =
        gateway.paramsByCall[saveIndex]!['item'] as Map<String, dynamic>;
    expect(item['url'], 'https://en.wikipedia.org/?curid=42');
    expect(item['query'], 'battery recycling');
    expect(item['rights_status'], 'UNKNOWN');

    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
  });

  testWidgets('sources, evidence, reports and ideas render persisted records', (
    tester,
  ) async {
    final gateway = FakeGateway();
    tester.view.physicalSize = const Size(1200, 2000);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() {
      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });
    gateway.responses['research.providers'] = fakeResearchProvidersJson();
    gateway.responses['research.get'] = {'research': fakeResearchDocJson()};
    await _pumpShell(
      tester,
      gateway: gateway,
      projects: [_fakeProjectWithMedia()],
    );
    await tester.tap(find.byTooltip('Advanced & Experimental'));
    await tester.pumpAndSettle();
    await tester.drag(find.byType(ListView).first, const Offset(0, -360));
    await tester.pumpAndSettle();

    await tester.ensureVisible(find.byKey(const Key('researchTabSources')));
    await tester.tap(find.byKey(const Key('researchTabSources')));
    await tester.pumpAndSettle();
    await tester.drag(find.byType(ListView).first, const Offset(0, -280));
    await tester.pumpAndSettle();
    expect(find.text('Battery recycling report'), findsOneWidget);
    expect(find.textContaining('Published: 2025-06-01'), findsOneWidget);
    expect(find.textContaining('Retrieved: 2026-11-06'), findsWidgets);

    await tester.drag(find.byType(ListView).first, const Offset(0, 800));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byKey(const Key('researchTabEvidence')));
    await tester.tap(find.byKey(const Key('researchTabEvidence')));
    await tester.pumpAndSettle();
    await tester.drag(find.byType(ListView).first, const Offset(0, -280));
    await tester.pumpAndSettle();
    expect(find.text('42 percent of lithium is recovered.'), findsOneWidget);
    expect(
      find.textContaining('quote verified in stored text'),
      findsOneWidget,
    );

    await tester.drag(find.byType(ListView).first, const Offset(0, 800));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byKey(const Key('researchTabReports')));
    await tester.tap(find.byKey(const Key('researchTabReports')));
    await tester.pumpAndSettle();
    await tester.drag(find.byType(ListView).first, const Offset(0, -260));
    await tester.pumpAndSettle();
    expect(find.text('Research report: Battery recycling'), findsOneWidget);
    await tester.tap(find.byKey(const Key('researchOpenReport_rp-1')));
    await tester.pumpAndSettle();
    expect(
      find.textContaining('Not independently fact-checked', findRichText: true),
      findsOneWidget,
    );
    expect(find.text('Claims'), findsOneWidget);
    await tester.tap(find.text('Close'));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('researchApprove_rp-1')));
    await tester.pumpAndSettle();
    final approve = gateway.methodsCalled.lastIndexOf('research.update');
    expect(gateway.paramsByCall[approve]!['kind'], 'reports');
    expect(
      (gateway.paramsByCall[approve]!['item']
          as Map<String, dynamic>)['status'],
      'approved',
    );

    await tester.drag(find.byType(ListView).first, const Offset(0, 800));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byKey(const Key('researchTabIdeas')));
    await tester.tap(find.byKey(const Key('researchTabIdeas')));
    await tester.pumpAndSettle();
    await tester.drag(find.byType(ListView).first, const Offset(0, -260));
    await tester.pumpAndSettle();
    expect(find.text('Battery recycling explained'), findsOneWidget);

    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
  });

  testWidgets('idea suggestions are saved without starting any render', (
    tester,
  ) async {
    final gateway = FakeGateway();
    tester.view.physicalSize = const Size(1200, 2000);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() {
      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });
    gateway.responses['research.providers'] = fakeResearchProvidersJson();
    gateway.responses['research.get'] = {'research': fakeResearchDocJson()};
    gateway.responses['research.ideas'] = {
      'proposals': [
        {
          'title': 'A new angle on recycling',
          'topic': 'Battery recycling',
          'angle': 'Compare the disputed figures.',
          'why': 'Saved records contain a dispute.',
          'source_ids': ['s-1'],
          'evidence_ids': ['e-1'],
          'missing_information': ['A primary source.'],
          'completeness': 'partial',
          'origin': 'generated',
        },
      ],
      'count': 1,
      'note': 'Suggestions only.',
    };
    await _pumpShell(
      tester,
      gateway: gateway,
      projects: [_fakeProjectWithMedia()],
    );
    await tester.tap(find.byTooltip('Advanced & Experimental'));
    await tester.pumpAndSettle();
    await tester.drag(find.byType(ListView).first, const Offset(0, -360));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byKey(const Key('researchTabIdeas')));
    await tester.tap(find.byKey(const Key('researchTabIdeas')));
    await tester.pumpAndSettle();
    await tester.drag(find.byType(ListView).first, const Offset(0, -240));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('researchSuggestIdeas')));
    await tester.pumpAndSettle();
    await tester.drag(find.byType(ListView).first, const Offset(0, -320));
    await tester.pumpAndSettle();
    expect(find.text('A new angle on recycling'), findsOneWidget);
    expect(
      find.textContaining('No engagement or trend metric'),
      findsOneWidget,
    );

    await tester.tap(
      find.byKey(const Key('researchSaveIdea_A new angle on recycling')),
    );
    await tester.pumpAndSettle();
    final add = gateway.methodsCalled.lastIndexOf('research.add');
    expect(gateway.paramsByCall[add]!['kind'], 'ideas');
    expect(gateway.methodsCalled, isNot(contains('render.start')));
    expect(gateway.methodsCalled, isNot(contains('queue.enqueue')));

    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
  });

  testWidgets('a provider key is saved without ever being displayed', (
    tester,
  ) async {
    final gateway = FakeGateway();
    await openResearch(tester, gateway);
    await tester.ensureVisible(find.byKey(const Key('researchKey_exa')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('researchKey_exa')));
    await tester.pumpAndSettle();
    await tester.enterText(
      find.byKey(const Key('researchKeyField')),
      'exa-secret-key-1234',
    );
    await tester.tap(find.byKey(const Key('researchKeySave')));
    await tester.pumpAndSettle();
    final index = gateway.methodsCalled.indexOf('research.provider.key.set');
    expect(index, isNot(-1));
    expect(gateway.paramsByCall[index]!['provider'], 'exa');
    expect(gateway.paramsByCall[index]!['key'], 'exa-secret-key-1234');
    expect(find.text('exa-secret-key-1234'), findsNothing);

    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
  });
  testWidgets('Ranking Studio is a real workspace with honest empty state', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['rankings.list'] = {'rankings': <dynamic>[]};
    gateway.responses['research.get'] = {'research': fakeResearchDocJson()};
    gateway.responses['assets.list'] = {'assets': <dynamic>[]};
    final state = AppState(gateway: gateway);
    state.projects = [ProjectSummary.fromJson(_fakeProjectWithMedia())];
    tester.view.physicalSize = const Size(1200, 3000);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() {
      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });
    await tester.pumpWidget(
      ChangeNotifierProvider<AppState>.value(
        value: state,
        child: const MaterialApp(home: RankingPage()),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('Ranking Studio'), findsWidgets);
    expect(find.textContaining('No rankings yet'), findsOneWidget);
    expect(find.byKey(const Key('rankingNewButton')), findsOneWidget);
    // The workspace loaded the project's real research and assets.
    expect(gateway.methodsCalled, contains('rankings.list'));
    expect(gateway.methodsCalled, contains('research.get'));
    expect(gateway.methodsCalled, contains('assets.list'));
    // No render was started just by opening the page.
    expect(gateway.methodsCalled, isNot(contains('rankings.render.start')));
    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
  });

  testWidgets('a ranking shows candidates, evidence labels and real blockers', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['rankings.list'] = {
      'rankings': [fakeRankingSummaryJson()],
    };
    gateway.responses['research.get'] = {'research': fakeResearchDocJson()};
    gateway.responses['assets.list'] = {'assets': <dynamic>[]};
    gateway.responses['rankings.get'] = {
      'ranking': fakeRankingDetailJson(emptyOrder: true),
    };
    final state = AppState(gateway: gateway);
    state.projects = [ProjectSummary.fromJson(_fakeProjectWithMedia())];
    tester.view.physicalSize = const Size(1200, 5000);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() {
      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });
    await tester.pumpWidget(
      ChangeNotifierProvider<AppState>.value(
        value: state,
        child: const MaterialApp(home: RankingPage()),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('Battery recycling ranked'));
    await tester.pumpAndSettle();
    expect(find.text('Lead-acid battery'), findsWidgets);
    expect(find.text('Lithium-ion battery'), findsWidgets);
    expect(find.text('supported'), findsOneWidget);
    expect(find.text('unverified'), findsOneWidget);
    expect(find.text('Set the ranking order.'), findsOneWidget);
    expect(find.textContaining('no evidence attached'), findsOneWidget);
    expect(find.byKey(const Key('rankingDiscover')), findsOneWidget);
    expect(find.byKey(const Key('rankingAddCandidate')), findsOneWidget);
    expect(find.byKey(const Key('rankingScript')), findsOneWidget);
    expect(find.byKey(const Key('rankingPlan')), findsOneWidget);
    expect(find.byKey(const Key('rankingRender')), findsOneWidget);
    expect(find.byKey(const Key('rankingApprove')), findsOneWidget);
    // Opening a ranking never starts a render or a search.
    expect(gateway.methodsCalled, isNot(contains('rankings.render.start')));
    expect(gateway.methodsCalled, isNot(contains('research.search')));
    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
  });

  testWidgets('discover and narrative call the engine with real identifiers', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['rankings.list'] = {
      'rankings': [fakeRankingSummaryJson()],
    };
    gateway.responses['research.get'] = {'research': fakeResearchDocJson()};
    gateway.responses['assets.list'] = {'assets': <dynamic>[]};
    gateway.responses['rankings.get'] = {'ranking': fakeRankingDetailJson()};
    gateway.responses['rankings.discover'] = {
      'ranking': fakeRankingDetailJson(),
      'added': ['c-3'],
      'skipped': 1,
    };
    gateway.responses['rankings.script'] = {
      'ranking': fakeRankingDetailJson(withScript: true),
    };
    final state = AppState(gateway: gateway);
    state.projects = [ProjectSummary.fromJson(_fakeProjectWithMedia())];
    tester.view.physicalSize = const Size(1200, 5000);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() {
      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });
    await tester.pumpWidget(
      ChangeNotifierProvider<AppState>.value(
        value: state,
        child: const MaterialApp(home: RankingPage()),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('Battery recycling ranked'));
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('rankingDiscover')));
    await tester.pumpAndSettle();
    final discover = gateway.methodsCalled.lastIndexOf('rankings.discover');
    expect(discover, isNot(-1));
    expect(gateway.paramsByCall[discover]!['project_id'], 'p1');
    expect(gateway.paramsByCall[discover]!['ranking_id'], 'rk-1');
    expect(state.lastNotice, contains('Added 1 candidate'));

    await tester.ensureVisible(find.byKey(const Key('rankingScript')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('rankingScript')));
    await tester.pumpAndSettle();
    final script = gateway.methodsCalled.lastIndexOf('rankings.script');
    expect(script, isNot(-1));
    expect(gateway.paramsByCall[script]!['ranking_id'], 'rk-1');
    expect(find.text('Opening hook'), findsOneWidget);
    await tester.tap(find.text('#1 Lead-acid battery'));
    await tester.pumpAndSettle();
    expect(
      find.textContaining('42 percent of lithium is recovered.'),
      findsWidgets,
    );
    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
  });

  testWidgets('a rendered ranking is reviewable, a draft is not', (
    tester,
  ) async {
    final gateway = FakeGateway();
    gateway.responses['rankings.list'] = {
      'rankings': [fakeRankingSummaryJson(stage: 'rendered')],
    };
    gateway.responses['research.get'] = {'research': fakeResearchDocJson()};
    gateway.responses['assets.list'] = {'assets': <dynamic>[]};
    gateway.responses['rankings.get'] = {
      'ranking': fakeRankingDetailJson(
        withScript: true,
        withPlan: true,
        rendered: true,
      ),
    };
    final state = AppState(gateway: gateway);
    state.projects = [ProjectSummary.fromJson(_fakeProjectWithMedia())];
    tester.view.physicalSize = const Size(1200, 6000);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() {
      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });
    await tester.pumpWidget(
      ChangeNotifierProvider<AppState>.value(
        value: state,
        child: const MaterialApp(home: RankingPage()),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('Battery recycling ranked'));
    await tester.pumpAndSettle();
    expect(find.text('1080x1920 · 12.5s · 2441 KB'), findsOneWidget);
    expect(find.textContaining('Narration: synthesized'), findsOneWidget);
    final approve = tester.widget<FilledButton>(
      find.byKey(const Key('rankingApprove')),
    );
    expect(approve.onPressed, isNotNull);
    await tester.ensureVisible(find.byKey(const Key('rankingApprove')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('rankingApprove')));
    await tester.pumpAndSettle();
    expect(find.text('Approve ranking'), findsOneWidget);
    await tester.enterText(
      find.byKey(const Key('rankingReviewerField')),
      'Ada',
    );
    await tester.tap(
      find.descendant(
        of: find.byType(AlertDialog),
        matching: find.widgetWithText(FilledButton, 'Approve'),
      ),
    );
    await tester.pumpAndSettle();
    final review = gateway.methodsCalled.lastIndexOf('rankings.review');
    expect(review, isNot(-1));
    expect(gateway.paramsByCall[review]!['decision'], 'approved');
    expect(gateway.paramsByCall[review]!['reviewer'], 'Ada');
    await tester.pumpWidget(const SizedBox());
    await tester.pumpAndSettle();
  });
}
