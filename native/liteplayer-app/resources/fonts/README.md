# Bundled fonts

Embedded into the binary by `slint-build` (imported from `ui/theme.slint`).
Only real static faces are shipped: the software renderer does not
synthesise bold or italic.

| File | Family / style | Source |
|---|---|---|
| SourceSerif4-Regular.ttf | Source Serif 4, 400 | adobe-fonts/source-serif release 4.005R, `source-serif-4.005_Desktop.zip`, `TTF/` |
| SourceSerif4-It.ttf | Source Serif 4, 400 italic | same |
| SourceSerif4-Semibold.ttf | Source Serif 4, 600 | same |
| NotoSans-Regular.ttf | Noto Sans, 400 | notofonts/notofonts.github.io `fonts/NotoSans/hinted/ttf/` |
| NotoSans-Medium.ttf | Noto Sans, 500 | same |
| NotoSans-SemiBold.ttf | Noto Sans, 600 | same |

Both families are licensed under the SIL Open Font License 1.1:
`OFL-SourceSerif4.txt`, `OFL-NotoSans.txt`. The release package installs
these texts under `licenses/fonts/`.
