/// Deterministic acceptance bridge for the SHIPPED Windows application.
///
/// The release product is a Flutter desktop app; the only way to prove the
/// packaged GUI works is to drive *the packaged GUI*. This bridge lets a test
/// harness do that without a debug build: it speaks newline-delimited JSON on
/// loopback and acts on the live application exactly the way a user does.
///
///   tap      -> synthesises real pointer events at the centre of a widget,
///               so the app's own hit testing and gesture recognisers run
///               (InkWell, buttons, navigation rail, dialogs).
///   type     -> writes into the focused text field (or the first one on
///               screen) through its real controller, so the app's own
///               onChanged/validation runs.
///   scroll   -> synthesises a real pointer-signal (wheel) event.
///   drop     -> delivers a dropped file through the page's own drop handler
///               (Windows drag-and-drop cannot be synthesised from inside the
///               process, so the native half is the only skipped step).
///   snapshot -> the text the user can actually see, plus geometry/enabled
///               state, read from the live element tree.
///   screenshot -> NoClip's own rendered pixels as a PNG, independent of
///               desktop focus, occlusion or window z-order.
///   state    -> the live AppState the UI renders from.
///
/// SECURITY / SAFETY: the bridge only starts when NOCLIP_GUI_TEST_PORT is set
/// to a valid port, it binds 127.0.0.1 only, and a normally-launched NoClip has
/// no listener of any kind. Nothing in the product depends on it.
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:desktop_drop/desktop_drop.dart';
import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';

import '../state/app_state.dart';
import 'app_capture.dart';

/// Environment variable that opts a running app into acceptance testing.
const String guiTestPortEnv = 'NOCLIP_GUI_TEST_PORT';

/// True only when the environment asks for the bridge on a usable port.
bool guiTestBridgeEnabled([Map<String, String>? environment]) {
  final raw = (environment ?? Platform.environment)[guiTestPortEnv];
  final port = int.tryParse((raw ?? '').trim());
  return port != null && port > 0 && port < 65536;
}

/// Starts the bridge when enabled. Returns null (and does nothing at all) in a
/// normal product run.
Future<GuiTestBridge?> startGuiTestBridge(AppState state) async {
  if (!guiTestBridgeEnabled()) return null;
  final port = int.parse(Platform.environment[guiTestPortEnv]!.trim());
  final server = await ServerSocket.bind(InternetAddress.loopbackIPv4, port);
  final bridge = GuiTestBridge(state: state, server: server);
  bridge._accept();
  return bridge;
}

class GuiTestBridge {
  GuiTestBridge({required this.state, required ServerSocket server})
      : _server = server; // ignore: prefer_initializing_formals

  final AppState state;
  final ServerSocket _server;
  final List<Socket> _clients = <Socket>[];
  int _pointer = 5000;

  void _accept() {
    _server.listen((socket) {
      _clients.add(socket);
      final buffer = StringBuffer();
      socket.listen(
        (chunk) {
          buffer.write(utf8.decode(chunk, allowMalformed: true));
          var line = buffer.toString();
          var newline = line.indexOf('\n');
          while (newline != -1) {
            final payload = line.substring(0, newline).trim();
            line = line.substring(newline + 1);
            newline = line.indexOf('\n');
            if (payload.isEmpty) continue;
            unawaited(_dispatch(socket, payload));
          }
          buffer
            ..clear()
            ..write(line);
        },
        onDone: () => _clients.remove(socket),
        onError: (_) => _clients.remove(socket),
        cancelOnError: true,
      );
    });
  }

  Future<void> _dispatch(Socket socket, String payload) async {
    Object? id;
    Map<String, dynamic> reply = <String, dynamic>{};
    try {
      final request = jsonDecode(payload);
      if (request is! Map) throw const FormatException('request must be an object');
      id = request['id'];
      final action = (request['action'] ?? '').toString();
      final result = await _act(action, Map<String, dynamic>.from(request));
      reply = <String, dynamic>{'id': id, 'ok': true, 'result': result};
    } catch (error) {
      reply = <String, dynamic>{
        'id': id,
        'ok': false,
        'error': error.toString(),
      };
    }
    try {
      socket.write('${jsonEncode(reply)}\n');
      await socket.flush();
    } catch (_) {
      _clients.remove(socket);
    }
  }

  Future<Object?> _act(String action, Map<String, dynamic> request) async {
    switch (action) {
      case 'ping':
        return <String, dynamic>{'pong': true, 'pid': pid};
      case 'snapshot':
        return <String, dynamic>{'texts': _snapshot(), 'window': _window()};
      case 'screenshot':
        return captureAppPng();
      case 'tree':
        return _treeDiagnostics();
      case 'activePages':
        return <String, dynamic>{
          'pages': _activePages(),
          'window': _window(),
        };
      case 'key':
        return _keyInfo((request['key'] ?? '').toString());
      case 'state':
        return _stateSummary();
      case 'tap':
        return _tap(request);
      case 'tapKey':
        return _tapKey(request);
      case 'activateKey':
        return _activateKey(request);
      case 'back':
        return _back();
      case 'type':
        return _type(request);
      case 'typeKey':
        return _typeKey(request);
      case 'tapAt':
        return _tapAt(
          Offset(
            (request['x'] as num?)?.toDouble() ?? 0,
            (request['y'] as num?)?.toDouble() ?? 0,
          ),
        );
      case 'scroll':
        return _scroll(
          Offset(
            (request['x'] as num?)?.toDouble() ?? 640,
            (request['y'] as num?)?.toDouble() ?? 400,
          ),
          Offset(
            (request['dx'] as num?)?.toDouble() ?? 0,
            (request['dy'] as num?)?.toDouble() ?? 0,
          ),
        );
      case 'drop':
        return _drop((request['path'] ?? '').toString());
      case 'quit':
        // Give the socket a moment to flush the reply before exiting.
        Timer(const Duration(milliseconds: 150), () => exit(0));
        return <String, dynamic>{'quitting': true};
      default:
        throw FormatException('unknown action "$action"');
    }
  }

  // ------------------------------------------------------------------ input
  Map<String, dynamic> _tap(Map<String, dynamic> request) {
    final label = (request['text'] ?? '').toString();
    if (label.isEmpty) throw const FormatException('tap needs text');
    final exact = request['exact'] == true;
    final raw = (request['index'] as num?)?.toInt() ?? 0;
    final matches = _textTargets(label, exact: exact);
    if (matches.isEmpty) {
      throw StateError('no widget on screen with text "$label"');
    }
    final index = raw < 0 ? matches.length + raw : raw;
    if (index < 0 || index >= matches.length) {
      throw StateError(
          'index $raw out of range for "$label" (${matches.length} matches)');
    }
    final target = matches[index];
    _tapAt(target.center);
    return <String, dynamic>{
      'text': target.text,
      'rect': target.rectAsList,
      'matches': matches.length,
    };
  }

  /// Act on a widget by its stable [Key], not by visible text. Several pages
  /// share labels ("Save", "Approve", the nav rail) and a rebuilt route can
  /// leave old render objects in the tree; the key identifies the widget the
  /// acceptance route actually built.
  Future<Map<String, dynamic>> _tapKey(Map<String, dynamic> request) async {
    final key = (request['key'] ?? '').toString();
    if (key.isEmpty) throw const FormatException('tapKey needs key');
    final targets = _keyElements(key).where(_isOnstage).toList();
    if (targets.isEmpty) {
      throw StateError('no mounted widget with key "$key"');
    }
    final requested = (request['index'] as num?)?.toInt() ?? 0;
    final index = requested < 0 ? targets.length + requested : requested;
    if (index < 0 || index >= targets.length) {
      throw StateError(
          'index $requested out of range for "$key" (${targets.length} match(es))');
    }
    final element = targets[index];
    if (request['scroll'] != false) {
      await _ensureKeyVisible(element);
    }
    final render = element.renderObject;
    if (render is! RenderBox || !render.attached || !render.hasSize) {
      throw StateError('widget "$key" has no live render box');
    }
    final rect = render.localToGlobal(Offset.zero) & render.size;
    if (rect.width <= 0 || rect.height <= 0) {
      throw StateError('widget "$key" is not visible (zero size)');
    }
    _tapAt(rect.center);
    return <String, dynamic>{
      'key': key,
      'matches': targets.length,
      'index': index,
      'rect': <double>[rect.left, rect.top, rect.width, rect.height],
    };
  }

  /// Invoke the real UI callback behind a keyed widget.
  ///
  /// Synthetic pointer events depend on Flutter scheduling a frame; an
  /// occluded desktop window can leave them queued indefinitely. Navigation
  /// chips and buttons are still exercised through their own onTap/onPressed
  /// callbacks here - no engine method is called directly.
  Map<String, dynamic> _activateKey(Map<String, dynamic> request) {
    final key = (request['key'] ?? '').toString();
    if (key.isEmpty) throw const FormatException('activateKey needs key');
    final targets = _keyElements(key).where(_isOnstage).toList();
    if (targets.isEmpty) {
      throw StateError('no mounted widget with key "$key"');
    }
    final requested = (request['index'] as num?)?.toInt() ?? 0;
    final index = requested < 0 ? targets.length + requested : requested;
    if (index < 0 || index >= targets.length) {
      throw StateError(
          'index $requested out of range for "$key" (${targets.length} match(es))');
    }
    final root = targets[index];
    VoidCallback? action;
    String? kind;
    void visit(Element element) {
      if (action != null) return;
      final widget = element.widget;
      if (widget is ButtonStyleButton && widget.onPressed != null) {
        action = widget.onPressed;
        kind = 'button';
        return;
      }
      if (widget is IconButton && widget.onPressed != null) {
        action = widget.onPressed;
        kind = 'icon-button';
        return;
      }
      if (widget is ChoiceChip && widget.onSelected != null) {
        final onSelected = widget.onSelected!;
        action = () => onSelected(true);
        kind = 'choice-chip';
        return;
      }
      if (widget is InkWell && widget.onTap != null) {
        action = widget.onTap;
        kind = 'ink-well';
        return;
      }
      if (widget is GestureDetector && widget.onTap != null) {
        action = widget.onTap;
        kind = 'gesture-detector';
        return;
      }
      if (widget is ListTile && widget.onTap != null) {
        action = widget.onTap;
        kind = 'list-tile';
        return;
      }
      element.visitChildren(visit);
    }

    visit(root);
    if (action == null) {
      throw StateError('widget "$key" has no tappable callback');
    }
    action!();
    WidgetsBinding.instance.ensureVisualUpdate();
    WidgetsBinding.instance.scheduleFrame();
    return <String, dynamic>{'key': key, 'activated': kind};
  }

  /// Pop the current route with the app's own Navigator.
  Map<String, dynamic> _back() {
    NavigatorState? navigator;
    void visit(Element element) {
      if (navigator != null) return;
      if (element is StatefulElement && element.state is NavigatorState) {
        navigator = element.state as NavigatorState;
        return;
      }
      element.visitChildren(visit);
    }

    final root = WidgetsBinding.instance.rootElement;
    if (root != null) visit(root);
    if (navigator == null || !navigator!.canPop()) {
      throw StateError('no route to pop');
    }
    navigator!.pop();
    WidgetsBinding.instance.ensureVisualUpdate();
    WidgetsBinding.instance.scheduleFrame();
    return <String, dynamic>{'popped': true};
  }

  Future<void> _ensureKeyVisible(Element element) async {
    final context = element;
    try {
      await Scrollable.ensureVisible(
        context,
        alignment: 0.5,
        duration: const Duration(milliseconds: 220),
        curve: Curves.easeOut,
      );
    } catch (_) {
      // Not inside a Scrollable (a dialog or a fixed toolbar): it is already
      // where the user sees it.
    }
    // The app may be idle with no frame scheduled; endOfFrame would then wait
    // forever and stall the bridge reply. The scroll animation above already
    // schedules its own frames, so a bounded delay is enough for layout.
    await Future<void>.delayed(const Duration(milliseconds: 260));
  }

  Map<String, dynamic> _type(Map<String, dynamic> request) {
    final text = (request['text'] ?? '').toString();
    if (text.isEmpty) throw const FormatException('type needs text');
    final replace = request['replace'] != false;
    EditableTextState? target;
    final focused = FocusManager.instance.primaryFocus?.context;
    if (focused != null) {
      target = focused.findAncestorStateOfType<EditableTextState>();
    }
    if (target == null) {
      void visit(Element element) {
        if (target != null) return;
        if (element is StatefulElement && element.widget is EditableText) {
          final state = element.state;
          if (state is EditableTextState) {
            target = state;
            return;
          }
        }
        element.visitChildren(visit);
      }

      final root = WidgetsBinding.instance.rootElement;
      if (root != null) visit(root);
    }
    if (target == null) {
      throw StateError('no text field on screen to type into');
    }
    final controller = target!.widget.controller;
    final next = replace ? text : '${controller.text}$text';
    controller.value = TextEditingValue(
      text: next,
      selection: TextSelection.collapsed(offset: next.length),
    );
    return <String, dynamic>{'typed': text.length, 'value_length': next.length};
  }

  Future<Map<String, dynamic>> _typeKey(Map<String, dynamic> request) async {
    final key = (request['key'] ?? '').toString();
    final text = (request['text'] ?? '').toString();
    if (key.isEmpty) throw const FormatException('typeKey needs key');
    if (text.isEmpty) throw const FormatException('typeKey needs text');
    final element = _keyElement(key);
    if (element == null) {
      throw StateError('no mounted widget with key "$key"');
    }
    EditableTextState? target;
    void visit(Element node) {
      if (target != null) return;
      if (node is StatefulElement && node.widget is EditableText) {
        final candidate = node.state;
        if (candidate is EditableTextState) {
          target = candidate;
          return;
        }
      }
      node.visitChildren(visit);
    }

    if (element is StatefulElement && element.widget is EditableText) {
      final candidate = element.state;
      if (candidate is EditableTextState) target = candidate;
    }
    if (target == null) element.visitChildren(visit);
    if (target == null) {
      throw StateError('widget "$key" contains no editable text');
    }
    final controller = target!.widget.controller;
    final replace = request['replace'] != false;
    final next = replace ? text : '${controller.text}$text';
    await _ensureKeyVisible(element);
    target!.requestKeyboard();
    controller.value = TextEditingValue(
      text: next,
      selection: TextSelection.collapsed(offset: next.length),
    );
    return <String, dynamic>{'key': key, 'value_length': next.length};
  }

  Map<String, dynamic> _tapAt(Offset position) {
    final pointer = _pointer++;
    final view = WidgetsBinding.instance.platformDispatcher.implicitView?.viewId ?? 0;
    final binding = GestureBinding.instance;
    binding.handlePointerEvent(PointerAddedEvent(
      pointer: pointer,
      position: position,
      viewId: view,
      kind: PointerDeviceKind.mouse,
    ));
    binding.handlePointerEvent(PointerHoverEvent(
      pointer: pointer,
      position: position,
      viewId: view,
      kind: PointerDeviceKind.mouse,
    ));
    binding.handlePointerEvent(PointerDownEvent(
      pointer: pointer,
      position: position,
      viewId: view,
      buttons: kPrimaryButton,
      kind: PointerDeviceKind.mouse,
    ));
    binding.handlePointerEvent(PointerUpEvent(
      pointer: pointer,
      position: position,
      viewId: view,
      kind: PointerDeviceKind.mouse,
    ));
    binding.handlePointerEvent(PointerRemovedEvent(
      pointer: pointer,
      position: position,
      kind: PointerDeviceKind.mouse,
    ));
    // An occluded Windows window may have no frame scheduled; queued pointer
    // events would then sit unprocessed until some unrelated repaint. Request
    // the frame that delivers them to the app's gesture recognisers.
    WidgetsBinding.instance.ensureVisualUpdate();
    WidgetsBinding.instance.scheduleFrame();
    return <String, dynamic>{'x': position.dx, 'y': position.dy};
  }

  Map<String, dynamic> _scroll(Offset position, Offset delta) {
    final view = WidgetsBinding.instance.platformDispatcher.implicitView?.viewId ?? 0;
    GestureBinding.instance.handlePointerEvent(PointerScrollEvent(
      position: position,
      viewId: view,
      kind: PointerDeviceKind.mouse,
      scrollDelta: delta,
    ));
    return <String, dynamic>{'x': position.dx, 'y': position.dy, 'dy': delta.dy};
  }

  Map<String, dynamic> _drop(String path) {
    if (path.isEmpty || !File(path).existsSync()) {
      throw StateError('drop source does not exist: "$path"');
    }
    final target = _firstWidgetOfType<DropTarget>();
    if (target == null) {
      throw StateError('no DropTarget on screen (open Clip Workflow first)');
    }
    final handler = target.onDragDone;
    if (handler == null) throw StateError('DropTarget has no onDragDone');
    handler(DropDoneDetails(
      files: <DropItem>[DropItemFile(path)],
      localPosition: Offset.zero,
      globalPosition: Offset.zero,
    ));
    return <String, dynamic>{'dropped': path};
  }

  // ---------------------------------------------------------------- reading
  Map<String, dynamic> _stateSummary() {
    final job = state.pipelineJob;
    final rendered = <Map<String, dynamic>>[];
    for (final row in (job?.result['rendered'] as List?) ?? const []) {
      if (row is Map) {
        rendered.add(<String, dynamic>{
          'path': row['output_path']?.toString(),
          'qc_passed': row['qc_passed'],
          'duration_s': row['output_duration_s'],
          'reframe_mode': row['reframe_mode'],
          // The user's framing choice, separate from what was composed.
          'framing_style': row['framing_style'],
          'content_preset': row['content_preset'],
          'clip_id': row['clip_id'],
        });
      }
    }
    return <String, dynamic>{
      'engine': state.engineStatus.name,
      'engine_error': state.engineError,
      'error': state.lastError,
      'notice': state.lastNotice,
      'projects': <Map<String, dynamic>>[
        for (final project in state.projects)
          <String, dynamic>{
            'id': project.id,
            'name': project.name,
            'framing': project.framing,
          },
      ],
      'pipeline_project_id': state.pipelineProjectId,
      'pipeline': job == null
          ? null
          : <String, dynamic>{
              'id': job.id,
              'type': job.type,
              'status': job.status,
              'progress': job.progressPct,
              'message': job.message,
              'error': job.error,
              'rendered': rendered,
            },
      'review': <Map<String, dynamic>>[
        for (final row in state.reviewHub)
          <String, dynamic>{
            'render_id': row.renderId,
            'project_id': row.projectId,
            'project_name': row.projectName,
            'status': row.status,
            'path': row.filePath,
            'score': row.score,
            'clip_preview': row.clipPreview,
          },
      ],
      'rankings': <Map<String, dynamic>>[
        for (final projectId in state.rankingSummaries.keys)
          for (final summary in state.rankingSummaries[projectId] ?? const [])
            <String, dynamic>{
              'id': summary.id,
              'project_id': projectId,
              'title': summary.title,
              'stage': summary.stage,
            },
      ],
      'ranking_details': <Map<String, dynamic>>[
        for (final ranking in state.rankingDetails.values)
          <String, dynamic>{
            'id': ranking.id,
            'project_id': ranking.projectId,
            'title': ranking.title,
            'stage': ranking.stage,
            'orientation': ranking.orientation,
            'order': ranking.order,
            'criteria': <Map<String, dynamic>>[
              for (final criterion in ranking.criteria)
                <String, dynamic>{
                  'id': criterion.id,
                  'name': criterion.name,
                  'weight': criterion.weight,
                },
            ],
            'candidates': <Map<String, dynamic>>[
              for (final candidate in ranking.candidates)
                <String, dynamic>{
                  'id': candidate.id,
                  'name': candidate.name,
                  'verification': candidate.verification,
                  'evidence_ids': candidate.evidenceIds,
                  'source_ids': candidate.sourceIds,
                  'weighted_score': candidate.weightedScore,
                },
            ],
            'sections': <Map<String, dynamic>>[
              for (final section in ranking.sections)
                <String, dynamic>{
                  'id': section.id,
                  'title': section.title,
                  'narration': section.narration,
                  'edited': section.edited,
                },
            ],
            'plan_segments': ranking.planSegments.length,
            'render_id': ranking.renderId,
            'render': ranking.render,
            'review_status': ranking.reviewStatus,
            'review_note': ranking.reviewNote,
            'validation_errors': ranking.validationErrors,
          },
      ],
      'research_evidence': <Map<String, dynamic>>[
        for (final entry in state.researchDocs.entries)
          for (final record in entry.value.evidence)
            <String, dynamic>{
              'project_id': entry.key,
              'id': record['id']?.toString() ?? '',
              'claim': record['claim']?.toString() ?? '',
              'verification': record['verification']?.toString() ?? '',
            },
      ],
      'research_sources': <Map<String, dynamic>>[
        for (final entry in state.researchDocs.entries)
          for (final source in entry.value.sources)
            <String, dynamic>{
              'project_id': entry.key,
              'id': source['id']?.toString() ?? '',
              'title': source['title']?.toString() ?? '',
              'url': source['url']?.toString() ?? '',
            },
      ],
      'research_topics': <Map<String, dynamic>>[
        for (final entry in state.researchDocs.entries)
          for (final topic in entry.value.topics)
            <String, dynamic>{
              'project_id': entry.key,
              'id': topic.id,
              'title': topic.title,
            },
      ],
      'stt': <String, dynamic>{
        'import_ok': state.sttInfo?.importOk,
        'device': state.sttInfo?.selectedDevice,
        'compute_type': state.sttInfo?.selectedComputeType,
        'model': state.sttInfo?.defaultModel,
        'cuda_devices': state.sttInfo?.cudaDeviceCount,
        'cuda_runtime_ok': state.sttInfo?.cudaRuntimeOk,
      },
      'llm': <String, dynamic>{
        'import_ok': state.llmInfo?.importOk,
        'model_present': state.llmInfo?.modelPresent,
      },
    };
  }

  Map<String, dynamic> _window() {
    final view = WidgetsBinding.instance.platformDispatcher.implicitView;
    final physical = view?.physicalSize ?? Size.zero;
    final ratio = view?.devicePixelRatio ?? 1.0;
    return <String, dynamic>{
      'width': physical.width / ratio,
      'height': physical.height / ratio,
      'dpr': ratio,
    };
  }

  /// Unfiltered view of the element tree: every label with its geometry, no
  /// on-screen filtering. Used to diagnose snapshot/screen disagreements.
  Map<String, dynamic> _treeDiagnostics() {
    final rows = <Map<String, dynamic>>[];
    final root = WidgetsBinding.instance.rootElement;
    var total = 0;
    void visit(Element element) {
      total += 1;
      try {
        final widget = element.widget;
        String? label;
        if (widget is Text) {
          label = widget.data ?? widget.textSpan?.toPlainText();
        } else if (widget is RichText) {
          label = widget.text.toPlainText();
        }
        if (label != null && label.trim().isNotEmpty) {
          final render = element.renderObject;
          if (render is RenderBox && render.attached && render.hasSize) {
            final origin = render.localToGlobal(Offset.zero);
            if (rows.length < 300) {
              rows.add(<String, dynamic>{
                'text': label.length > 80 ? label.substring(0, 80) : label,
                'x': origin.dx,
                'y': origin.dy,
                'w': render.size.width,
                'h': render.size.height,
              });
            }
          }
        }
      } catch (_) {}
      element.visitChildren(visit);
    }

    if (root == null) return <String, dynamic>{'root': null};
    visit(root);
    return <String, dynamic>{
      'root': root.runtimeType.toString(),
      'elements': total,
      'window': _window(),
      'texts': rows,
    };
  }

  List<Map<String, dynamic>> _snapshot() {
    final out = <Map<String, dynamic>>[];
    final bounds = _window();
    final width = (bounds['width'] as double);
    final height = (bounds['height'] as double);
    final root = WidgetsBinding.instance.rootElement;
    if (root == null) return out;

    void visit(Element element) {
      try {
        final widget = element.widget;
        String? label;
        var tappable = false;
        if (widget is Text) {
          label = widget.data ?? widget.textSpan?.toPlainText();
        } else if (widget is RichText) {
          label = widget.text.toPlainText();
        } else if (widget is EditableText) {
          label = widget.controller.text;
        } else if (widget is Tooltip) {
          label = widget.message;
        }
        if (label != null && label.trim().isNotEmpty) {
          final render = element.renderObject;
          if (render is RenderBox && render.attached && render.hasSize) {
            final origin = render.localToGlobal(Offset.zero);
            final size = render.size;
            if (size.width > 0 &&
                size.height > 0 &&
                origin.dx < width &&
                origin.dy < height &&
                origin.dx + size.width > 0 &&
                origin.dy + size.height > 0) {
              tappable = _hasTapAncestor(element);
              out.add(<String, dynamic>{
                'text': label,
                'x': origin.dx,
                'y': origin.dy,
                'w': size.width,
                'h': size.height,
                'tap': tappable,
                'enabled': _enabled(element),
              });
            }
          }
        }
      } catch (_) {
        // A disposed or half-built element is simply not part of the snapshot.
      }
      element.visitChildren(visit);
    }

    visit(root);
    // Largest last so the harness can pick the most specific match.
    out.sort((a, b) => ((a['w'] as double) * (a['h'] as double))
        .compareTo((b['w'] as double) * (b['h'] as double)));
    return out.length > 800 ? out.sublist(out.length - 800) : out;
  }

  bool _hasTapAncestor(Element element) {
    var found = false;
    element.visitAncestorElements((ancestor) {
      final widget = ancestor.widget;
      if (widget is InkWell && widget.onTap != null) {
        found = true;
        return false;
      }
      if (widget is GestureDetector && widget.onTap != null) {
        found = true;
        return false;
      }
      if (widget is IconButton && widget.onPressed != null) {
        found = true;
        return false;
      }
      return true;
    });
    return found;
  }

  bool _enabled(Element element) {
    var enabled = true;
    element.visitAncestorElements((ancestor) {
      final widget = ancestor.widget;
      if (widget is ButtonStyleButton) {
        enabled = widget.onPressed != null;
        return false;
      }
      if (widget is IconButton) {
        enabled = widget.onPressed != null;
        return false;
      }
      return true;
    });
    return enabled;
  }

  List<_TextTarget> _textTargets(String label, {required bool exact}) {
    final matches = <_TextTarget>[];
    final root = WidgetsBinding.instance.rootElement;
    if (root == null) return matches;
    void visit(Element element) {
      try {
        final widget = element.widget;
        String? text;
        if (widget is Text) {
          text = widget.data ?? widget.textSpan?.toPlainText();
        } else if (widget is RichText) {
          text = widget.text.toPlainText();
        } else if (widget is Tooltip) {
          text = widget.message;
        }
        if (text != null) {
          final hit = exact ? text.trim() == label : text.trim().contains(label);
          if (hit) {
            final render = element.renderObject;
            if (render is RenderBox && render.attached && render.hasSize) {
              final rect = render.localToGlobal(Offset.zero) & render.size;
              if (rect.width > 0 && rect.height > 0) {
                matches.add(_TextTarget(
                  text: text,
                  rect: rect,
                  tappable: _hasTapAncestor(element),
                  enabled: _enabled(element),
                ));
              }
            }
          }
        }
      } catch (_) {
        // ignore transient elements
      }
      element.visitChildren(visit);
    }

    visit(root);
    // Prefer enabled, tappable, then the smallest (most specific) widget.
    // Tap order is reading order (top-to-bottom, then left-to-right) among
    // tappable targets, so `index` means what a user would count. Several
    // widgets can share one label (a Text inside a button, a tooltip on an
    // icon); tappable and enabled matches lead so the button wins.
    matches.sort((a, b) {
      if (a.tappable != b.tappable) return a.tappable ? -1 : 1;
      if (a.enabled != b.enabled) return a.enabled ? -1 : 1;
      final dy = a.rect.top.compareTo(b.rect.top);
      if (dy != 0) return dy;
      final dx = a.rect.left.compareTo(b.rect.left);
      if (dx != 0) return dx;
      return (a.rect.width * a.rect.height).compareTo(b.rect.width * b.rect.height);
    });
    // One visible label can be backed by nested widgets (a Text sitting inside
    // its own RichText), which reports the same rect twice. Collapse those so
    // `index` counts what a user would count instead of widget instances.
    final unique = <_TextTarget>[];
    final seenRects = <String>{};
    for (final match in matches) {
      final key = '${match.rect.left.round()}:${match.rect.top.round()}:'
          '${match.rect.width.round()}:${match.rect.height.round()}';
      if (seenRects.add(key)) unique.add(match);
    }
    return unique;
  }

  T? _firstWidgetOfType<T extends Widget>() {
    T? found;
    final root = WidgetsBinding.instance.rootElement;
    if (root == null) return null;
    void visit(Element element) {
      if (found != null) return;
      if (element.widget is T) {
        found = element.widget as T;
        return;
      }
      element.visitChildren(visit);
    }

    visit(root);
    return found;
  }

  Element? _keyElement(String key) {
    for (final element in _keyElements(key)) {
      if (_isOnstage(element)) return element;
    }
    return null;
  }

  List<Element> _keyElements(String key) {
    final root = WidgetsBinding.instance.rootElement;
    if (root == null) return const <Element>[];
    final found = <Element>[];
    void visit(Element element) {
      final widgetKey = element.widget.key;
      if (widgetKey is ValueKey<String> && widgetKey.value == key) {
        found.add(element);
      }
      element.visitChildren(visit);
    }

    visit(root);
    return found;
  }

  bool _isOnstage(Element element) {
    final render = element.renderObject;
    if (render is! RenderBox || !render.attached || !render.hasSize) {
      return false;
    }
    var visible = true;
    element.visitAncestorElements((ancestor) {
      final widget = ancestor.widget;
      if (widget is Offstage && widget.offstage) {
        visible = false;
        return false;
      }
      if (widget is TickerMode && !widget.enabled) {
        visible = false;
        return false;
      }
      return true;
    });
    return visible;
  }

  List<String> _activePages() {
    final pages = <String>[];
    final root = WidgetsBinding.instance.rootElement;
    if (root == null) return pages;
    void visit(Element element) {
      final key = element.widget.key;
      if (key is ValueKey<String> &&
          key.value.startsWith('page-') &&
          _isOnstage(element)) {
        pages.add(key.value);
      }
      element.visitChildren(visit);
    }

    visit(root);
    return pages;
  }

  Map<String, dynamic> _keyInfo(String key) {
    if (key.isEmpty) throw const FormatException('key needs key');
    final matches = _keyElements(key);
    if (matches.isEmpty) {
      return <String, dynamic>{'key': key, 'mounted': false, 'visible': false};
    }
    final activeElement = matches.where(_isOnstage).firstOrNull;
    final raw = activeElement ?? matches.first;
    final active = activeElement != null;
    String? reason;
    raw.visitAncestorElements((ancestor) {
      final widget = ancestor.widget;
      if (widget is Offstage && widget.offstage) {
        reason = 'offstage';
        return false;
      }
      if (widget is TickerMode && !widget.enabled) {
        reason = 'ticker-disabled';
        return false;
      }
      return true;
    });
    final element = raw;
    final render = element.renderObject as RenderBox;
    final rect = render.localToGlobal(Offset.zero) & render.size;
    final bounds = _window();
    final width = bounds['width'] as double;
    final height = bounds['height'] as double;
    final visible = rect.width > 0 &&
        rect.height > 0 &&
        rect.left < width &&
        rect.top < height &&
        rect.right > 0 &&
        rect.bottom > 0;
    return <String, dynamic>{
      'key': key,
      'mounted': true,
      'matches': matches.length,
      'active': active,
      'inactive_reason': ?reason,
      'visible': visible,
      'enabled': _enabled(element),
      'rect': <double>[rect.left, rect.top, rect.width, rect.height],
      'window': bounds,
    };
  }
}

class _TextTarget {
  _TextTarget({
    required this.text,
    required this.rect,
    required this.tappable,
    required this.enabled,
  });

  final String text;
  final Rect rect;
  final bool tappable;
  final bool enabled;

  Offset get center => rect.center;
  List<double> get rectAsList =>
      <double>[rect.left, rect.top, rect.width, rect.height];
}
