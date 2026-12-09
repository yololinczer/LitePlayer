# Phase 11B.12 — технический RC

## Added

Новых функций в этой фазе нет. Добавлены offline certification checks и отдельный
native checklist Linux/Windows. Проверка реального звука и дисплея ещё требуется.

## Changed

`ui.appearance` явно включён в setuptools packages. Ресурсы и appearance/editor
проверяются после установки wheel и sdist вне checkout.

## Fixed

PlayerBar публиковал принятую обложку в QLabel.pixmap, тогда как painter использовал
другой источник. Теперь он обновляет фактический источник рисунка; stale URL,
generation и deleted-widget guards сохранены. Пустой результат очищает fade/обложку.

## Known issues

- Dark/Light на заполненных страницах: около 0.55–0.60 с в offscreen измерении.
- Recommendations: создание 60 rows около 0.30 с; model/view миграция отложена.
- Lyrics: 30–200 строк примерно 17–134 мс; synthetic 1000 — около 1.4 с.
- Saved lists остаются QWidget-per-track; большие списки требуют дальнейшей оптимизации.
- CoverLoader ограничивает память 64 entries; самостоятельного дискового eviction нет.
- Native Linux/Windows audio, dialogs, HiDPI, multi-monitor и длительная сессия
  требуют [ручной сертификации](manual-certification.md).
- Лицензия проекта не определена: **публичная публикация заблокирована**.

Текущая версия metadata остаётся `1.0.0rc1`. Для выпуска этой существенной UI-миграции
предлагается `1.0.0rc2`; bump должен быть отдельным решением владельца.
