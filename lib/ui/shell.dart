import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../engine/engine_gateway.dart';
import '../state/app_state.dart';
import 'pages/analytics_page.dart';
import 'pages/auto_clipper_page.dart';
import 'pages/autonomy_page.dart';
import 'pages/batch_page.dart';
import 'pages/campaigns_page.dart';
import 'pages/clip_finder_page.dart';
import 'pages/dashboard_page.dart';
import 'pages/diagnostics_page.dart';
import 'pages/editor_page.dart';
import 'pages/locked_page.dart';
import 'pages/media_library_page.dart';
import 'pages/projects_page.dart';
import 'pages/publishing_page.dart';
import 'pages/ranking_page.dart';
import 'pages/research_page.dart';
import 'pages/review_page.dart';
import 'pages/settings_page.dart';
import 'pages/video_review_page.dart';
import 'pages/workflows_page.dart';
import 'widgets/brand.dart';
import 'widgets/common.dart';

/// One page inside a workspace section (a tab when the section has several).
class NavPage {
  const NavPage({required this.label, required this.icon, this.phase});

  final String label;
  final IconData icon;

  /// When set, the page is planned and renders [LockedPage] instead of a
  /// fake screen.
  final int? phase;

  bool get locked => phase != null;
}

/// Callback used by pages that need to move the user somewhere else.
/// Sections with several pages address one by [tab].
typedef NavRoute = void Function(String section, [String? tab]);

/// The creator workspace now has **seven primary destinations plus one
/// Advanced & Experimental area**. The core journey is deliberately linear:
///
///   Projects & Videos -> Create Clips -> Review & Edit -> Publish
///
/// Research, Ranking Studio, Workflow Automation and Autonomous Creator are
/// optional and live behind one clearly labelled advanced section. They are
/// not required to import, process, review or publish a video.
class NavSection {
  const NavSection({
    required this.label,
    required this.icon,
    required this.selectedIcon,
    required this.pages,
  });

  final String label;
  final IconData icon;
  final IconData selectedIcon;
  final List<NavPage> pages;

  bool get isLocked => pages.every((page) => page.locked);
  int? get phase => isLocked ? pages.first.phase : null;
}

const String kAdvancedSectionLabel = 'Advanced & Experimental';

const List<NavSection> kNavSections = [
  NavSection(
    label: 'Dashboard',
    icon: Icons.dashboard_outlined,
    selectedIcon: Icons.dashboard,
    pages: [NavPage(label: 'Overview', icon: Icons.dashboard)],
  ),
  NavSection(
    label: 'Projects & Videos',
    icon: Icons.video_library_outlined,
    selectedIcon: Icons.video_library,
    pages: [
      NavPage(label: 'Projects', icon: Icons.folder),
      NavPage(label: 'Media Library', icon: Icons.video_library),
    ],
  ),
  NavSection(
    label: 'Create Clips',
    icon: Icons.auto_awesome_outlined,
    selectedIcon: Icons.auto_awesome,
    pages: [
      NavPage(label: 'Clip Workflow', icon: Icons.bolt),
      NavPage(label: 'Batch', icon: Icons.playlist_play),
      NavPage(label: 'Clip Finder', icon: Icons.auto_awesome),
    ],
  ),
  NavSection(
    label: 'Review & Edit',
    icon: Icons.rate_review_outlined,
    selectedIcon: Icons.rate_review,
    pages: [
      NavPage(label: 'Video Review', icon: Icons.smart_display),
      NavPage(label: 'Project Review', icon: Icons.fact_check),
      NavPage(label: 'Editor', icon: Icons.content_cut),
    ],
  ),
  NavSection(
    label: 'Publish',
    icon: Icons.publish_outlined,
    selectedIcon: Icons.publish,
    pages: [
      NavPage(label: 'YouTube', icon: Icons.publish),
      NavPage(label: 'Campaigns', icon: Icons.campaign),
    ],
  ),
  NavSection(
    label: 'Analytics',
    icon: Icons.insights_outlined,
    selectedIcon: Icons.insights,
    pages: [NavPage(label: 'Analytics', icon: Icons.insights)],
  ),
  NavSection(
    label: 'Settings',
    icon: Icons.settings_outlined,
    selectedIcon: Icons.settings,
    pages: [
      NavPage(label: 'Preferences', icon: Icons.settings),
      NavPage(label: 'Diagnostics', icon: Icons.monitor_heart),
    ],
  ),
  NavSection(
    label: kAdvancedSectionLabel,
    icon: Icons.science_outlined,
    selectedIcon: Icons.science,
    pages: [
      NavPage(label: 'Research', icon: Icons.travel_explore),
      NavPage(label: 'Ranking Studio', icon: Icons.leaderboard),
      NavPage(label: 'Workflows', icon: Icons.account_tree),
      NavPage(label: 'Autonomous Creator', icon: Icons.auto_awesome),
    ],
  ),
];

class ShellPage extends StatefulWidget {
  const ShellPage({super.key});

  @override
  State<ShellPage> createState() => _ShellPageState();
}

class _ShellPageState extends State<ShellPage> {
  int _sectionIndex = 0;
  final Map<int, int> _tabBySection = {};

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final wide = MediaQuery.of(context).size.width >= 1100;
    final section = kNavSections[_sectionIndex];
    final tabIndex = _tabBySection[_sectionIndex] ?? 0;

    return Scaffold(
      body: SafeArea(
        child: Row(
          children: [
            SizedBox(
              width: wide ? 200 : 80,
              child: _Rail(
                items: kNavSections.map((item) {
                  if (item.label != kAdvancedSectionLabel) return item;
                  return NavSection(
                    label: item.label,
                    icon: item.icon,
                    selectedIcon: item.selectedIcon,
                    pages: item.pages,
                  );
                }).toList(),
                selectedIndex: _sectionIndex,
                extended: wide,
                engineStatus: state.engineStatus,
                onSelected: (index) => setState(() => _sectionIndex = index),
              ),
            ),
            const VerticalDivider(width: 1),
            Expanded(
              child: _SectionBody(
                key: ValueKey('section-${section.label}'),
                section: section,
                tabIndex: tabIndex,
                state: state,
                onTabSelected: (index) =>
                    setState(() => _tabBySection[_sectionIndex] = index),
                navigate: _goTo,
              ),
            ),
          ],
        ),
      ),
    );
  }

  /// Navigate by SECTION label and optional page label. Page labels are
  /// matched case-insensitively so a rename of a tab is one edit, not a hunt
  /// through every call site.
  void _goTo(String sectionLabel, [String? tabLabel]) {
    final sectionIndex = kNavSections.indexWhere(
      (item) => item.label == sectionLabel,
    );
    if (sectionIndex < 0) return;
    var tab = _tabBySection[sectionIndex] ?? 0;
    if (tabLabel != null) {
      final section = kNavSections[sectionIndex];
      final found = section.pages.indexWhere(
        (page) => page.label.toLowerCase() == tabLabel.toLowerCase(),
      );
      if (found >= 0) tab = found;
    }
    setState(() {
      _sectionIndex = sectionIndex;
      _tabBySection[sectionIndex] = tab;
    });
  }
}

class _SectionBody extends StatelessWidget {
  const _SectionBody({
    super.key,
    required this.section,
    required this.tabIndex,
    required this.state,
    required this.onTabSelected,
    required this.navigate,
  });

  final NavSection section;
  final int tabIndex;
  final AppState state;
  final ValueChanged<int> onTabSelected;
  final NavRoute navigate;

  @override
  Widget build(BuildContext context) {
    final page = section.pages[tabIndex.clamp(0, section.pages.length - 1)];
    final widget = page.locked
        ? LockedPage(label: page.label, phase: page.phase ?? 0)
        : _buildPage(page.label);
    final pageBody = KeyedSubtree(
      key: ValueKey('page-${page.label}'),
      child: widget,
    );
    final advanced = section.label == kAdvancedSectionLabel;

    if (section.pages.length == 1) {
      return advanced ? _AdvancedPageBody(child: pageBody) : pageBody;
    }
    return Column(
      children: [
        _TabStrip(
          section: section,
          selected: tabIndex,
          onSelected: onTabSelected,
        ),
        const Divider(height: 1),
        Expanded(
          child: advanced ? _AdvancedPageBody(child: pageBody) : pageBody,
        ),
      ],
    );
  }

  Widget _buildPage(String label) {
    switch (label) {
      case 'Overview':
        return DashboardPage(onNavigate: navigate);
      case 'Workflows':
        return const WorkflowsPage();
      case 'Autonomous Creator':
        return const AutonomyPage();
      case 'Research':
        return const ResearchPage();
      case 'Projects':
        return const ProjectsPage();
      case 'Clip Workflow':
        return AutoClipperPage(
          onReview: () => navigate('Review & Edit', 'Video Review'),
        );
      case 'Editor':
        return const EditorPage();
      case 'Batch':
        return const BatchPage();
      case 'Ranking Studio':
        return const RankingPage();
      case 'Media Library':
        return const MediaLibraryPage();
      case 'Clip Finder':
        return const ClipFinderPage();
      case 'Video Review':
        return const VideoReviewPage();
      case 'Project Review':
        return const ReviewPage();
      case 'YouTube':
        return const PublishingPage();
      case 'Campaigns':
        return const CampaignsPage();
      case 'Analytics':
        return const AnalyticsPage();
      case 'Preferences':
        return const SettingsPage();
      case 'Diagnostics':
        return const DiagnosticsPage();
      default:
        return LockedPage(label: label, phase: 0);
    }
  }
}

/// A single, visible boundary between the core product and optional
/// experimental tools. No feature is removed and no permission changes.
class _AdvancedPageBody extends StatelessWidget {
  const _AdvancedPageBody({required this.child});

  final Widget child;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Column(
      children: [
        Container(
          width: double.infinity,
          color: scheme.tertiaryContainer.withValues(alpha: 0.55),
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
          child: Row(
            children: [
              Icon(
                Icons.science_outlined,
                size: 16,
                color: scheme.onTertiaryContainer,
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  'Advanced & experimental: optional tools that are not needed '
                  'to import, process, review or publish a clip.',
                  style: Theme.of(context).textTheme.bodySmall
                      ?.copyWith(color: scheme.onTertiaryContainer),
                ),
              ),
            ],
          ),
        ),
        Expanded(child: child),
      ],
    );
  }
}

class _TabStrip extends StatelessWidget {
  const _TabStrip({
    required this.section,
    required this.selected,
    required this.onSelected,
  });

  final NavSection section;
  final int selected;
  final ValueChanged<int> onSelected;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return SizedBox(
      height: 48,
      child: ListView(
        scrollDirection: Axis.horizontal,
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
        children: [
          for (final (index, page) in section.pages.indexed)
            Padding(
              padding: const EdgeInsets.only(right: 6),
              child: Tooltip(
                message: page.locked
                    ? '${page.label} (planned)'
                    : '${section.label} · ${page.label}',
                child: ChoiceChip(
                  key: ValueKey('tab-${page.label}'),
                  selected: index == selected,
                  onSelected: (_) => onSelected(index),
                  avatar: Icon(
                    page.icon,
                    size: 16,
                    color: index == selected
                        ? scheme.onSecondaryContainer
                        : null,
                  ),
                  label: Text(page.label),
                ),
              ),
            ),
        ],
      ),
    );
  }
}

class _Rail extends StatelessWidget {
  const _Rail({
    required this.items,
    required this.selectedIndex,
    required this.extended,
    required this.engineStatus,
    required this.onSelected,
  });

  final List<NavSection> items;
  final int selectedIndex;
  final bool extended;
  final EngineStatus engineStatus;
  final ValueChanged<int> onSelected;

  @override
  Widget build(BuildContext context) {
    return Column(
      children: [
        Padding(
          padding: EdgeInsets.fromLTRB(
            extended ? 16 : 12,
            14,
            extended ? 12 : 12,
            4,
          ),
          child: Center(
            child: BrandMark(
              key: const ValueKey('brand-mark'),
              size: extended ? 30 : 36,
              markOnly: !extended,
            ),
          ),
        ),
        EngineStatusChip(status: engineStatus),
        Expanded(
          child: SingleChildScrollView(
            child: Column(
              children: [
                for (final (index, item) in items.indexed)
                  _RailButton(
                    key: ValueKey('nav-${item.label}'),
                    item: item,
                    selected: index == selectedIndex,
                    extended: extended,
                    onTap: () => onSelected(index),
                  ),
                const SizedBox(height: 12),
              ],
            ),
          ),
        ),
      ],
    );
  }
}

class _RailButton extends StatelessWidget {
  const _RailButton({
    super.key,
    required this.item,
    required this.selected,
    required this.extended,
    required this.onTap,
  });

  final NavSection item;
  final bool selected;
  final bool extended;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final color = selected ? scheme.primary : scheme.onSurfaceVariant;

    final badge = Badge(
      isLabelVisible: item.isLocked,
      label: const Text('SOON'),
      backgroundColor: scheme.tertiaryContainer,
      textColor: scheme.onTertiaryContainer,
      child: Icon(
        selected ? item.selectedIcon : item.icon,
        size: 22,
        color: color,
      ),
    );

    final Widget content;
    if (extended) {
      content = Padding(
        padding: const EdgeInsets.symmetric(horizontal: 12),
        child: Row(
          children: [
            badge,
            const SizedBox(width: 12),
            Expanded(
              child: Text(
                item.label,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  color: color,
                  fontWeight: selected ? FontWeight.w600 : FontWeight.w400,
                ),
              ),
            ),
          ],
        ),
      );
    } else {
      content = Center(child: badge);
    }

    return Tooltip(
      message: item.isLocked ? '${item.label} (planned)' : item.label,
      waitDuration: const Duration(milliseconds: 400),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
        child: Material(
          color: selected ? scheme.secondaryContainer : Colors.transparent,
          borderRadius: BorderRadius.circular(10),
          child: InkWell(
            onTap: onTap,
            borderRadius: BorderRadius.circular(10),
            child: SizedBox(height: 42, child: content),
          ),
        ),
      ),
    );
  }
}
