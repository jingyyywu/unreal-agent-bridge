# Recipe: setup_media_playback

**Intent**: set up video playback on a surface -- the standard MediaPlayer +
FileMediaSource + MediaTexture trio, wired, plus the display material.
**Applies when**: any UE project; screens, billboards, video walls.
**Executor**: python (`agent_bridge_assets.create_media_pipeline` +
author_material recipe for the display surface).
**Status**: verified (combined test pass, 2026-07-14).

## Key calls

```python
import agent_bridge_assets as aba
trio = aba.create_media_pipeline("/Game/Media", "Lobby", file_path="C:/videos/loop.mp4")
# Display material: emissive-driven so it glows like a screen
m = aba.create_material("/Game/Media", "M_LobbyScreen")
tex = aba.add_texture_param(m, "Screen", trio["texture"])
aba.connect_output(tex, "", "emissive")
aba.finalize(m)
```

## Domain knowledge

- The trio must be wired: MediaTexture.media_player -> the player; playback
  at runtime needs an OpenSource call (player.open_source(source) from BP
  BeginPlay or `play_on_open` on the player + a MediaPlaylist).
- File paths: FileMediaSource stores a path; relative-to-Content paths travel
  with the project, absolute paths don't -- prefer copying media under
  Content/Movies and using ./Movies/... style paths.
- Screen material: emissive (not base color) reads as a lit screen; consider
  `unlit` shading model for pure displays.

## Acceptance

Opening the MediaPlayer asset and hitting play shows the video; the material
preview shows the texture; a mesh with the material displays video in PIE
(when runtime open logic exists).
