import 'package:flutter/material.dart';

/// The NoClip identity used across the desktop shell.
///
/// Assets are generated from one drawing by `tools/generate_brand_assets.py`,
/// so the icon in the sidebar, the startup screen and the Windows executable
/// are the same mark rather than three unrelated approximations.
class BrandMark extends StatelessWidget {
  const BrandMark({super.key, this.size = 34, this.markOnly = false});

  final double size;
  final bool markOnly;

  @override
  Widget build(BuildContext context) {
    final dark = Theme.of(context).brightness == Brightness.dark;
    final asset = markOnly
        ? 'assets/branding/noclip_icon.png'
        : dark
        ? 'assets/branding/noclip_logo_dark.png'
        : 'assets/branding/noclip_logo_light.png';
    return Semantics(
      label: 'NoClip',
      image: true,
      child: ExcludeSemantics(
        child: Image.asset(
          asset,
          height: size,
          fit: BoxFit.contain,
          filterQuality: FilterQuality.high,
        ),
      ),
    );
  }
}

/// Startup screen. It stays up only until [AppState.initialize] completes, so
/// it does not add an artificial delay to engine startup.
///
/// The lockup and the tagline are composed here rather than baked into the
/// splash artwork, so the spacing stays correct in any window size and the
/// mark is never shown twice.
class BrandSplash extends StatelessWidget {
  const BrandSplash({super.key});

  static const Color background = Color(0xFF070C1A);
  static const Color accent = Color(0xFF1FE4FF);
  static const Color taglineColor = Color(0xFF8FB3D9);

  @override
  Widget build(BuildContext context) {
    // Material (not just ColoredBox) so the labels inherit a real text style;
    // bare Text widgets outside Material render with debug underlines.
    return Material(
      color: background,
      child: LayoutBuilder(
        builder: (context, constraints) {
          final height = constraints.maxHeight.isFinite
              ? constraints.maxHeight
              : 720.0;
          final compact = height < 460;
          final logoHeight = (height * 0.125).clamp(compact ? 48.0 : 64.0, 132.0);
          return Center(
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 32, vertical: 24),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  BrandMark(size: logoHeight),
                  SizedBox(height: compact ? 14 : 22),
                  Text(
                    'FIND   •   CLIP   •   SHARE',
                    style: TextStyle(
                      color: taglineColor,
                      fontSize: compact ? 9 : 11,
                      fontWeight: FontWeight.w600,
                      letterSpacing: compact ? 3.4 : 4.6,
                    ),
                  ),
                  SizedBox(height: compact ? 22 : 38),
                  SizedBox(
                    width: compact ? 16 : 20,
                    height: compact ? 16 : 20,
                    child: const CircularProgressIndicator(
                      strokeWidth: 2,
                      color: accent,
                    ),
                  ),
                  SizedBox(height: compact ? 10 : 13),
                  Text(
                    'Starting local engine…',
                    style: TextStyle(
                      color: const Color(0xD9B9D8F8),
                      fontSize: compact ? 10 : 11.5,
                      letterSpacing: 0.4,
                    ),
                  ),
                ],
              ),
            ),
          );
        },
      ),
    );
  }
}
