import 'package:flutter_test/flutter_test.dart';

import 'package:ai_clipper/ui/pages/video_review_page.dart';

void main() {
  test('samples five distinct interior frames in ascending order', () {
    final times = reviewFrameTimes(20);
    expect(times, hasLength(5));
    expect(times.first, greaterThan(0));
    expect(times.last, lessThan(20));
    for (var index = 1; index < times.length; index++) {
      expect(times[index], greaterThan(times[index - 1]));
    }
  });

  test('short renders keep distinct timestamps', () {
    final times = reviewFrameTimes(0.5);
    expect(times, hasLength(5));
    expect(times.toSet(), hasLength(5));
    expect(times.every((at) => at > 0 && at < 0.5), isTrue);
  });

  test('unknown or invalid duration produces no fake frames', () {
    expect(reviewFrameTimes(0), isEmpty);
    expect(reviewFrameTimes(-3), isEmpty);
    expect(reviewFrameTimes(double.nan), isEmpty);
    expect(reviewFrameTimes(double.infinity), isEmpty);
  });
}
