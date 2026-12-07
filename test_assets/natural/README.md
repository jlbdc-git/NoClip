# Natural test media

Real footage used to judge editorial quality and reframing on material that was
not authored for the test. The deterministic tests in `engine/tests` stay the
source of truth for correctness; these files exist so the output can be watched
the way a viewer would watch it.

| file | what it is | source | licence |
| --- | --- | --- | --- |
| `talking_head_90s.mp4` | single speaker, locked-off camera, indoor interview | "Science Speaks – Talking to Women in Science (Liz, Epidemiologist)", NIOSH, Wikimedia Commons — excerpt 00:30–02:00 | Public domain |
| `silence_gaps_70s.mp4` | title cards, B-roll and pauses between spoken answers | same source — excerpt 00:00–01:10 | Public domain |
| `crowded_wide_90s.mp4` | wide landscape shot of a shop floor with several people walking through | `test_assets/real_irl_two_people_640x360.mp4` — excerpt 17:30–19:00 | project test asset |
| `fast_motion_90s.mp4` | handheld night footage, subjects walking/running, rapid cuts | same source — excerpt 02:05–03:35 | project test asset |

Two-person conversation coverage comes from the existing
`test_assets/natural_two_person_90s.mp4` (salon two-shot).

Re-derive the excerpts (they are trimmed and re-encoded so the files stay small
and seek accurately):

```bash
ffmpeg -ss 30 -t 90 -i <source> -vf scale=1280:-2 -c:v libx264 -crf 24 \
       -c:a aac -b:a 96k -movflags +faststart talking_head_90s.mp4
```

These are not used by unit tests, so a missing file only skips the natural-media
review, never a correctness check.
