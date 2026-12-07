import 'dart:convert';
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';

/// Boundary rendered around the whole application. The acceptance bridge uses
/// it to capture NoClip's own pixels, so evidence does not depend on which
/// desktop window happens to be foreground.
final GlobalKey appCaptureBoundaryKey = GlobalKey(
  debugLabel: 'noclip-app-capture',
);

/// Render the live application to a PNG and return it as base64.
Future<Map<String, Object>> captureAppPng() async {
  RenderRepaintBoundary? boundary;
  for (var attempt = 0; attempt < 12; attempt += 1) {
    final render = appCaptureBoundaryKey.currentContext?.findRenderObject();
    if (render is RenderRepaintBoundary && render.hasSize) {
      boundary = render;
      break;
    }
    WidgetsBinding.instance.ensureVisualUpdate();
    WidgetsBinding.instance.scheduleFrame();
    await Future<void>.delayed(const Duration(milliseconds: 100));
  }
  if (boundary == null) {
    throw StateError('application capture boundary is not mounted');
  }

  ui.Image? image;
  for (var attempt = 0; attempt < 8 && image == null; attempt += 1) {
    try {
      image = await boundary.toImage(pixelRatio: 1.0);
    } catch (_) {
      WidgetsBinding.instance.ensureVisualUpdate();
      WidgetsBinding.instance.scheduleFrame();
      await Future<void>.delayed(const Duration(milliseconds: 120));
    }
  }
  if (image == null) {
    throw StateError('could not rasterise the application');
  }
  try {
    final bytes = await image.toByteData(format: ui.ImageByteFormat.png);
    if (bytes == null) {
      throw StateError('application raster produced no PNG bytes');
    }
    return <String, Object>{
      'png_base64': base64Encode(bytes.buffer.asUint8List()),
      'width': image.width,
      'height': image.height,
    };
  } finally {
    image.dispose();
  }
}
