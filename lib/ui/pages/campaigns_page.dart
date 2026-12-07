import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../models/models.dart';
import '../../state/app_state.dart';
import '../widgets/common.dart';

/// Campaigns (Phase 7): the publishing profiles a project is checked against.
///
/// A campaign carries platform, target durations, hashtags, disclosures,
/// branding and — the part the compliance engine treats as the sharpest
/// edge — the **authorization** of the underlying footage. Unknown rights
/// are the honest default for imported media, and the engine refuses to
/// pass a project whose rights nobody has recorded.
class CampaignsPage extends StatefulWidget {
  const CampaignsPage({super.key});

  @override
  State<CampaignsPage> createState() => _CampaignsPageState();
}

class _CampaignsPageState extends State<CampaignsPage> {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final state = context.read<AppState>();
      state.refreshCampaigns();
      state.refreshProjects();
    });
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final projects = state.projects.where((p) => !p.isCorrupt).toList();

    return Scaffold(
      appBar: AppBar(
        title: const Text('Campaigns'),
        actions: [
          IconButton(
            tooltip: 'Refresh',
            onPressed: () {
              state.refreshCampaigns();
              state.refreshProjects();
            },
            icon: const Icon(Icons.refresh),
          ),
          const SizedBox(width: 8),
        ],
      ),
      floatingActionButton: FloatingActionButton.extended(
        onPressed: () => _openCampaignSheet(context),
        icon: const Icon(Icons.add),
        label: const Text('New campaign'),
      ),
      body: state.campaigns.isEmpty
          ? EmptyState(
              icon: Icons.campaign_outlined,
              title: 'No campaigns yet',
              message: 'A campaign is a publishing profile: platform, target '
                  'durations, hashtags, disclosures, branding and the '
                  'authorization of your footage. Attach projects to a '
                  'campaign, then run a compliance check on them.',
              action: FilledButton.icon(
                onPressed: () => _openCampaignSheet(context),
                icon: const Icon(Icons.add),
                label: const Text('Create the first campaign'),
              ),
            )
          : ListView.builder(
              padding: const EdgeInsets.all(16),
              itemCount: state.campaigns.length,
              itemBuilder: (context, index) {
                final campaign = state.campaigns[index];
                return _CampaignCard(
                  campaign: campaign,
                  projects: projects,
                );
              },
            ),
    );
  }
}

class _CampaignCard extends StatelessWidget {
  const _CampaignCard({required this.campaign, required this.projects});

  final Campaign campaign;
  final List<ProjectSummary> projects;

  IconData get _platformIcon {
    switch (campaign.platform) {
      case 'tiktok':
        return Icons.music_note_outlined;
      case 'youtube_shorts':
        return Icons.play_circle_outline;
      case 'instagram_reels':
      case 'facebook_reels':
        return Icons.camera_alt_outlined;
      case 'x':
        return Icons.tag;
      default:
        return Icons.public_outlined;
    }
  }

  Color _authorizationColor(BuildContext context) {
    switch (campaign.authorization) {
      case 'own':
        return const Color(0xFF2E7D32);
      case 'licensed':
      case 'authorized':
        return const Color(0xFF1565C0);
      default:
        return const Color(0xFFB26A00);
    }
  }

  String _authorizationLabel(String authorization) {
    switch (authorization) {
      case 'own':
        return 'OWN footage';
      case 'licensed':
        return 'LICENSED';
      case 'authorized':
        return 'AUTHORIZED';
      default:
        return 'UNKNOWN rights';
    }
  }

  @override
  Widget build(BuildContext context) {
    final state = context.read<AppState>();
    final attached = campaign.projectIds
        .map((id) => projects.where((p) => p.id == id).firstOrNull)
        .whereType<ProjectSummary>()
        .toList();

    return Card(
      margin: const EdgeInsets.only(bottom: 12),
      child: ExpansionTile(
        leading: Icon(_platformIcon, size: 28),
        title: Text(campaign.name, style: Theme.of(context).textTheme.titleMedium),
        subtitle: Text(
          '${campaign.platform} · ${campaign.durations.isEmpty ? "any length" : campaign.durations.map((d) => "${d.round()}s").join("/")} · ${campaign.projectIds.length} project(s)',
        ),
        childrenPadding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
        children: [
          Align(
            alignment: Alignment.centerLeft,
            child: Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [
                Chip(
                  avatar: Icon(Icons.shield_outlined,
                      size: 18, color: _authorizationColor(context)),
                  label: Text(_authorizationLabel(campaign.authorization),
                      style: TextStyle(color: _authorizationColor(context))),
                  backgroundColor:
                      _authorizationColor(context).withValues(alpha: 0.08),
                ),
                if (campaign.captionsRequired)
                  const Chip(avatar: Icon(Icons.closed_caption_outlined, size: 18),
                      label: Text('Captions required')),
                for (final tag in campaign.hashtags) Chip(label: Text(tag)),
              ],
            ),
          ),
          if (campaign.disclosure.isNotEmpty) ...[
            const SizedBox(height: 8),
            KeyValueRow(keyLabel: 'Disclosure', value: campaign.disclosure),
          ],
          if (campaign.branding['handle']?.isNotEmpty == true) ...[
            const SizedBox(height: 8),
            KeyValueRow(
                keyLabel: 'Branding', value: campaign.branding['handle'] ?? ''),
          ],
          const SizedBox(height: 12),
          Align(
            alignment: Alignment.centerLeft,
            child: Text('Attached projects',
                style: Theme.of(context).textTheme.labelLarge),
          ),
          const SizedBox(height: 6),
          if (attached.isEmpty)
            const Text('None - attach a project below.',
                style: TextStyle(color: Colors.grey))
          else
            for (final project in attached)
              ListTile(
                dense: true,
                contentPadding: EdgeInsets.zero,
                leading: const Icon(Icons.movie_outlined),
                title: Text(project.name),
                trailing: IconButton(
                  tooltip: 'Detach project',
                  icon: const Icon(Icons.link_off),
                  onPressed: () => state.detachProjectFromCampaign(
                      campaign.id, project.id),
                ),
              ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 8,
            children: [
              OutlinedButton.icon(
                onPressed: () => _attachProjectDialog(context, state),
                icon: const Icon(Icons.link),
                label: const Text('Attach project'),
              ),
              OutlinedButton.icon(
                onPressed: () => _openCampaignSheet(context,
                    existing: campaign),
                icon: const Icon(Icons.edit_outlined),
                label: const Text('Edit'),
              ),
              OutlinedButton.icon(
                onPressed: () => _confirmDelete(context, state),
                icon: const Icon(Icons.delete_outline),
                label: const Text('Delete'),
              ),
            ],
          ),
        ],
      ),
    );
  }

  void _attachProjectDialog(BuildContext context, AppState state) {
    final unattached = projects
        .where((p) => !campaign.projectIds.contains(p.id))
        .toList();
    if (unattached.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(const SnackBar(
          content: Text('Every project is already attached or none exist.')));
      return;
    }
    showDialog<void>(
      context: context,
      builder: (context) => SimpleDialog(
        title: Text('Attach to "${campaign.name}"'),
        children: [
          for (final project in unattached)
            SimpleDialogOption(
              onPressed: () {
                Navigator.pop(context);
                state.attachProjectToCampaign(campaign.id, project.id);
              },
              child: Text(project.name),
            ),
        ],
      ),
    );
  }

  void _confirmDelete(BuildContext context, AppState state) {
    showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Delete campaign?'),
        content: Text(
            '"${campaign.name}" will be removed and its ${campaign.projectIds.length} '
            'project(s) detached. Projects, clips and renders are kept.'),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context),
              child: const Text('Cancel')),
          FilledButton(
              onPressed: () {
                Navigator.pop(context);
                state.deleteCampaign(campaign.id);
              },
              child: const Text('Delete')),
        ],
      ),
    );
  }
}

Future<void> _openCampaignSheet(BuildContext context,
    {Campaign? existing}) async {
  final created = await showModalBottomSheet<String?>(
    context: context,
    isScrollControlled: true,
    builder: (context) => _CampaignSheet(existing: existing),
  );
  if (created != null && context.mounted) {
    ScaffoldMessenger.of(context)
        .showSnackBar(SnackBar(content: Text(created)));
  }
}

class _CampaignSheet extends StatefulWidget {
  const _CampaignSheet({this.existing});

  final Campaign? existing;

  @override
  State<_CampaignSheet> createState() => _CampaignSheetState();
}

class _CampaignSheetState extends State<_CampaignSheet> {
  late final TextEditingController _name =
      TextEditingController(text: widget.existing?.name ?? '');
  late final TextEditingController _disclosure =
      TextEditingController(text: widget.existing?.disclosure ?? '');
  late final TextEditingController _handle = TextEditingController(
      text: widget.existing?.branding['handle'] ?? '');
  late final TextEditingController _durations = TextEditingController(
      text: widget.existing?.durations.map((d) => d.round()).join(', ') ?? '');
  late final TextEditingController _hashtags = TextEditingController(
      text: widget.existing?.hashtags.map((h) => h.substring(1)).join(', ') ??
          '');
  late String _platform = widget.existing?.platform ?? 'generic';
  late String _authorization = widget.existing?.authorization ?? 'unknown';
  late bool _captionsRequired = widget.existing?.captionsRequired ?? false;
  String? _error;
  bool _saving = false;

  static const _platforms = <String, String>{
    'generic': 'Generic (any platform)',
    'tiktok': 'TikTok',
    'youtube_shorts': 'YouTube Shorts',
    'instagram_reels': 'Instagram Reels',
    'facebook_reels': 'Facebook Reels',
    'x': 'X',
    'linkedin': 'LinkedIn',
  };

  static const _authorizations = <String, String>{
    'unknown': 'Unknown - rights not recorded yet',
    'own': 'Own footage (I recorded it)',
    'licensed': 'Licensed (licence on file)',
    'authorized': 'Authorized by the owner',
  };

  @override
  void dispose() {
    _name.dispose();
    _disclosure.dispose();
    _handle.dispose();
    _durations.dispose();
    _hashtags.dispose();
    super.dispose();
  }

  Future<void> _save() async {
    setState(() {
      _saving = true;
      _error = null;
    });
    final durations = <double>[];
    for (final part in _durations.text.split(',')) {
      final trimmed = part.trim();
      if (trimmed.isEmpty) continue;
      final value = double.tryParse(trimmed);
      if (value == null) {
        setState(() {
          _error = 'Durations must be numbers (seconds): "$trimmed"';
          _saving = false;
        });
        return;
      }
      durations.add(value);
    }
    final fields = <String, dynamic>{
      'name': _name.text,
      'platform': _platform,
      'durations': durations,
      'hashtags': _hashtags.text
          .split(',')
          .map((t) => t.trim())
          .where((t) => t.isNotEmpty)
          .toList(),
      'disclosure': _disclosure.text,
      'branding': {'handle': _handle.text},
      'authorization': _authorization,
      'captions_required': _captionsRequired,
    };
    final state = context.read<AppState>();
    final error = widget.existing == null
        ? await state.createCampaign(fields)
        : await state.updateCampaign(widget.existing!.id, fields);
    if (!mounted) return;
    if (error != null) {
      setState(() {
        _error = error;
        _saving = false;
      });
      return;
    }
    Navigator.pop(context, 'Saved.');
  }

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: EdgeInsets.only(
        left: 16,
        right: 16,
        top: 16,
        bottom: MediaQuery.of(context).viewInsets.bottom + 16,
      ),
      child: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(widget.existing == null ? 'New campaign' : 'Edit campaign',
                style: Theme.of(context).textTheme.titleLarge),
            const SizedBox(height: 12),
            TextField(
              controller: _name,
              autofocus: widget.existing == null,
              decoration: const InputDecoration(
                  labelText: 'Name', border: OutlineInputBorder()),
            ),
            const SizedBox(height: 12),
            DropdownButtonFormField<String>(
              initialValue: _platform,
              decoration: const InputDecoration(
                  labelText: 'Platform', border: OutlineInputBorder()),
              items: _platforms.entries
                  .map((e) => DropdownMenuItem(value: e.key, child: Text(e.value)))
                  .toList(),
              onChanged: (value) => setState(() => _platform = value ?? 'generic'),
            ),
            const SizedBox(height: 12),
            DropdownButtonFormField<String>(
              initialValue: _authorization,
              decoration: const InputDecoration(
                  labelText: 'Footage authorization',
                  helperText:
                      'The compliance engine refuses to pass projects with unknown rights.',
                  border: OutlineInputBorder()),
              items: _authorizations.entries
                  .map((e) => DropdownMenuItem(value: e.key, child: Text(e.value)))
                  .toList(),
              onChanged: (value) =>
                  setState(() => _authorization = value ?? 'unknown'),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: _durations,
              decoration: const InputDecoration(
                  labelText: 'Target durations (seconds, comma separated)',
                  hintText: '21, 34',
                  border: OutlineInputBorder()),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: _hashtags,
              decoration: const InputDecoration(
                  labelText: 'Hashtags (comma separated)',
                  hintText: 'launch, devtools',
                  border: OutlineInputBorder()),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: _handle,
              decoration: const InputDecoration(
                  labelText: 'Branding handle (optional)',
                  hintText: '@acme',
                  border: OutlineInputBorder()),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: _disclosure,
              decoration: const InputDecoration(
                  labelText: 'Disclosure (optional)',
                  hintText: 'Paid partnership with...',
                  border: OutlineInputBorder()),
            ),
            const SizedBox(height: 4),
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text('Captions required'),
              subtitle: const Text(
                  'Fail the compliance check when a render has no captions.'),
              value: _captionsRequired,
              onChanged: (value) => setState(() => _captionsRequired = value),
            ),
            if (_error != null) ...[
              const SizedBox(height: 4),
              Text(_error!,
                  style: TextStyle(color: Theme.of(context).colorScheme.error)),
            ],
            const SizedBox(height: 12),
            FilledButton(
              onPressed: _saving ? null : _save,
              child: Text(_saving ? 'Saving...' : 'Save campaign'),
            ),
          ],
        ),
      ),
    );
  }
}
