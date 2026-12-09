//! Keyboard shortcuts: which key press means which action.
//!
//! The decision is a pure function of the key press and a small UI context,
//! so it is tested without a window. `ui.rs` only collects the input and
//! runs the resolved [`Action`] through existing window functions.
//!
//! Letter and symbol shortcuts match the *physical* key by default, so they
//! behave the same on the Latin and Russian layouts and ignore Caps Lock.
//! The physical code comes from the winit adapter ([`winit_input`]); events
//! that never passed through winit (tests, the control socket without a
//! physical code, IME commits) fall back to the logical text.

pub mod winit_input;

use std::cell::Cell;
use std::rc::Rc;
use std::time::{Duration, Instant};

/// How long `g` waits for the second key of `g g`.
pub const PREFIX_WINDOW: Duration = Duration::from_secs(1);

/// A physical key position, named after the US QWERTY layout.
/// `Other` is a real key that no shortcut uses: it stops the logical
/// fallback, so a different key that happens to type `/` stays text-only.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum PhysKey {
    A, B, C, D, E, F, G, H, I, J, K, L, M,
    N, O, P, Q, R, S, T, U, V, W, X, Y, Z,
    Slash,
    Other,
}

const LETTERS: [PhysKey; 26] = {
    use PhysKey::*;
    [A, B, C, D, E, F, G, H, I, J, K, L, M, N, O, P, Q, R, S, T, U, V, W, X, Y, Z]
};

impl PhysKey {
    /// Logical fallback: the key a US layout would need to type `text`.
    fn from_text(text: &str) -> Option<Self> {
        let mut chars = text.chars();
        let c = chars.next()?;
        if chars.next().is_some() {
            return None;
        }
        if c.is_ascii_alphabetic() {
            return Some(LETTERS[(c.to_ascii_lowercase() as u8 - b'a') as usize]);
        }
        (c == '/').then_some(PhysKey::Slash)
    }

    /// Socket spelling, the same as the W3C/winit code: `KeyJ`, `Slash`.
    fn from_code(code: &str) -> Option<Self> {
        if code == "Slash" {
            return Some(PhysKey::Slash);
        }
        let letter = code.strip_prefix("Key")?;
        Self::from_text(letter).filter(|k| *k != PhysKey::Slash)
    }

    /// The glyph a US layout types for this key, for synthetic events.
    fn us_text(self, shift: bool) -> String {
        match self {
            PhysKey::Slash => if shift { "?" } else { "/" }.into(),
            PhysKey::Other => String::new(),
            letter => {
                let i = LETTERS.iter().position(|k| *k == letter).unwrap_or(0) as u8;
                let c = (b'a' + i) as char;
                if shift { c.to_ascii_uppercase() } else { c }.to_string()
            }
        }
    }
}

/// Layout-independent keys, recognised by Slint's key text.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Named {
    Escape, Enter, Space, Up, Down, Left, Right, Home, End,
}

const NAMED: [(Named, slint::platform::Key); 8] = [
    (Named::Escape, slint::platform::Key::Escape),
    (Named::Enter, slint::platform::Key::Return),
    (Named::Up, slint::platform::Key::UpArrow),
    (Named::Down, slint::platform::Key::DownArrow),
    (Named::Left, slint::platform::Key::LeftArrow),
    (Named::Right, slint::platform::Key::RightArrow),
    (Named::Home, slint::platform::Key::Home),
    (Named::End, slint::platform::Key::End),
];

impl Named {
    fn from_text(text: &str) -> Option<Self> {
        if text == " " {
            return Some(Named::Space);
        }
        NAMED
            .iter()
            .find(|(_, key)| slint::SharedString::from(*key) == text)
            .map(|(named, _)| *named)
    }

    fn text(self) -> slint::SharedString {
        match self {
            Named::Space => " ".into(),
            other => NAMED
                .iter()
                .find(|(named, _)| *named == other)
                .map(|(_, key)| (*key).into())
                .unwrap_or_default(),
        }
    }

    fn from_name(name: &str) -> Option<Self> {
        Some(match name {
            "Escape" => Named::Escape,
            "Enter" => Named::Enter,
            "Space" => Named::Space,
            "Up" => Named::Up,
            "Down" => Named::Down,
            "Left" => Named::Left,
            "Right" => Named::Right,
            "Home" => Named::Home,
            "End" => Named::End,
            _ => return None,
        })
    }
}

/// What the user can do with the keyboard. One variant per action; the
/// window functions that perform them already exist.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Action {
    FocusSearch,
    Back,
    SelectAll,
    /// Esc: close the actions menu if it is open, otherwise go back.
    Dismiss,
    TogglePlay,
    CursorUp,
    CursorDown,
    CursorLeft,
    CursorRight,
    /// First / last row or tile of the loaded page.
    CursorFirst,
    CursorLast,
    Activate,
    NextTrack,
    PreviousTrack,
    /// Queue screen: move the selected occurrence one row down / up.
    MoveItemDown,
    MoveItemUp,
}

impl Action {
    /// Holding a key repeats only movement; one-shot actions fire once.
    fn repeats(self) -> bool {
        matches!(
            self,
            Action::CursorUp | Action::CursorDown | Action::CursorLeft | Action::CursorRight
        )
    }
}

/// The UI state a shortcut may depend on.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub struct Context {
    /// The Library screen (not Queue / Now Playing) is shown.
    pub library: bool,
    /// The Library shows the album grid.
    pub grid: bool,
    /// The full Queue screen is shown (not the Library side panel).
    pub queue: bool,
    pub search_focused: bool,
    /// Opaque identity of what is shown (screen, section, open album...).
    /// A pending `g` only completes in the view where it was pressed.
    pub view: u64,
}

/// Where a binding applies.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Scope {
    Global,
    /// Not while the search field has focus.
    OutsideSearch,
    Library,
    Grid,
    /// The full Queue screen.
    Queue,
    /// A list with a keyboard cursor: the Library or the Queue screen.
    List,
}

impl Scope {
    fn allows(self, c: Context) -> bool {
        match self {
            Scope::Global => true,
            Scope::OutsideSearch => !c.search_focused,
            Scope::Library => c.library,
            Scope::Grid => c.library && c.grid,
            Scope::Queue => c.queue,
            Scope::List => c.library || c.queue,
        }
    }
}

/// Requirement for one modifier.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Mod {
    Any,
    On,
    Off,
}

impl Mod {
    fn allows(self, pressed: bool) -> bool {
        match self {
            Mod::Any => true,
            Mod::On => pressed,
            Mod::Off => !pressed,
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum KeyRef {
    Phys(PhysKey),
    Named(Named),
    /// The typed character, from whichever key produced it (0.5 matched
    /// `/` this way: Russian layouts type it with Shift+Backslash).
    Glyph(char),
}

#[derive(Clone, Copy, Debug)]
struct Binding {
    /// The first key of a two-key sequence (`g g`); `None` for single keys.
    after: Option<PhysKey>,
    key: KeyRef,
    ctrl: Mod,
    alt: Mod,
    shift: Mod,
    scope: Scope,
    action: Action,
}

const fn bind(key: KeyRef, ctrl: Mod, alt: Mod, shift: Mod, scope: Scope, action: Action) -> Binding {
    Binding { after: None, key, ctrl, alt, shift, scope, action }
}

/// `first` then `key`, both without modifiers.
const fn seq(first: PhysKey, key: PhysKey, scope: Scope, action: Action) -> Binding {
    Binding {
        after: Some(first),
        key: KeyRef::Phys(key),
        ctrl: Mod::Off,
        alt: Mod::Off,
        shift: Mod::Off,
        scope,
        action,
    }
}

/// Default shortcuts. Ordered: the first match wins (Alt+Left is Back
/// before plain Left moves in the grid). These are the shortcuts LitePlayer
/// 0.5 had; the Cyrillic copies of K and A are gone because the physical
/// match covers every layout.
const BINDINGS: &[Binding] = {
    use Action::*;
    use KeyRef::{Named as N, Phys as P};
    use Mod::{Any, Off, On};
    &[
        bind(P(PhysKey::K), On, Any, Any, Scope::Global, FocusSearch),
        bind(P(PhysKey::Slash), Any, Any, Off, Scope::OutsideSearch, FocusSearch),
        bind(KeyRef::Glyph('/'), Any, Any, Any, Scope::OutsideSearch, FocusSearch),
        bind(N(Named::Left), Any, On, Any, Scope::Global, Back),
        bind(P(PhysKey::A), On, Any, Any, Scope::Library, SelectAll),
        bind(N(Named::Escape), Any, Any, Any, Scope::Global, Dismiss),
        bind(N(Named::Space), Any, Any, Any, Scope::OutsideSearch, TogglePlay),
        bind(N(Named::Up), Any, Any, Any, Scope::List, CursorUp),
        bind(N(Named::Down), Any, Any, Any, Scope::List, CursorDown),
        bind(N(Named::Left), Any, Any, Any, Scope::Grid, CursorLeft),
        bind(N(Named::Right), Any, Any, Any, Scope::Grid, CursorRight),
        bind(N(Named::Enter), Any, Any, Any, Scope::List, Activate),
        // 0.6-A2: letter navigation; 0.6-A4 extends the list keys to the
        // Queue screen and gives Shift+J/K the Queue moves.
        bind(P(PhysKey::J), Off, Off, Off, Scope::List, CursorDown),
        bind(P(PhysKey::K), Off, Off, Off, Scope::List, CursorUp),
        bind(P(PhysKey::H), Off, Off, Off, Scope::Grid, CursorLeft),
        bind(P(PhysKey::L), Off, Off, Off, Scope::Grid, CursorRight),
        seq(PhysKey::G, PhysKey::G, Scope::List, CursorFirst),
        bind(P(PhysKey::G), Off, Off, On, Scope::List, CursorLast),
        bind(N(Named::Home), Any, Any, Any, Scope::List, CursorFirst),
        bind(N(Named::End), Any, Any, Any, Scope::List, CursorLast),
        bind(P(PhysKey::N), Off, Off, Off, Scope::OutsideSearch, NextTrack),
        bind(P(PhysKey::N), Off, Off, On, Scope::OutsideSearch, PreviousTrack),
        bind(P(PhysKey::J), Off, Off, On, Scope::Queue, MoveItemDown),
        bind(P(PhysKey::K), Off, Off, On, Scope::Queue, MoveItemUp),
    ]
};

/// How letter and symbol shortcuts are matched.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub enum MatchMode {
    /// By key position (default): the same keys on every layout.
    #[default]
    Physical,
    /// By the typed character: for Dvorak/Colemak users who want the
    /// letters, not the positions. Non-Latin layouts get no letter shortcuts.
    Logical,
}

impl MatchMode {
    /// `LITEPLAYER_KEY_MATCH=logical` selects the logical mode; there is no
    /// settings UI for it yet.
    pub fn from_env() -> Self {
        match std::env::var("LITEPLAYER_KEY_MATCH").as_deref() {
            Ok("logical") => MatchMode::Logical,
            _ => MatchMode::Physical,
        }
    }
}

/// One key press as the root focus scope saw it.
#[derive(Clone, Debug, Default)]
pub struct KeyInput {
    pub text: String,
    /// Set only for presses that came through winit (or a synthetic press
    /// that names its physical key).
    pub physical: Option<PhysKey>,
    pub ctrl: bool,
    pub alt: bool,
    pub shift: bool,
    pub repeat: bool,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Resolution {
    Run(Action),
    /// A held one-shot key: consumed, nothing happens.
    Swallow,
    /// Not a shortcut here: the key continues as usual.
    Ignore,
}

/// The first key of a sequence: when, which key, and where it was pressed.
#[derive(Clone, Copy, Debug)]
struct Pending {
    at: Instant,
    key: PhysKey,
    context: Context,
}

/// Clones share the pending prefix, so the winit adapter can cancel it.
#[derive(Clone, Debug, Default)]
pub struct Keymap {
    pub mode: MatchMode,
    /// Not a mode: it lives at most `PREFIX_WINDOW`, only in the view where
    /// it started, and only changes the meaning of the next key.
    pending: Rc<Cell<Option<Pending>>>,
}

impl Keymap {
    pub fn new(mode: MatchMode) -> Self {
        Self { mode, ..Default::default() }
    }

    /// Something other than a key happened (a click, a touch, the window
    /// lost focus): a half-typed sequence must not complete afterwards.
    pub fn interrupt(&self) {
        self.pending.set(None);
    }

    pub fn resolve(&self, input: &KeyInput, context: Context, now: Instant) -> Resolution {
        let named = Named::from_text(&input.text);
        let phys = match (self.mode, input.physical) {
            (MatchMode::Physical, Some(p)) => Some(p),
            _ => PhysKey::from_text(&input.text),
        };
        let matches = |b: &&Binding| {
            let key = match b.key {
                KeyRef::Named(n) => named == Some(n),
                KeyRef::Phys(p) => named.is_none() && phys == Some(p),
                KeyRef::Glyph(c) => input.text.chars().eq(std::iter::once(c)),
            };
            key && b.ctrl.allows(input.ctrl)
                && b.alt.allows(input.alt)
                && b.shift.allows(input.shift)
                && b.scope.allows(context)
        };
        // Any key ends a pending prefix; if it does not complete a sequence
        // it is handled as usual, never swallowed.
        let pending = self
            .pending
            .take()
            .filter(|p| now.saturating_duration_since(p.at) <= PREFIX_WINDOW && p.context == context)
            .map(|p| p.key);
        let hit = pending
            .and_then(|first| BINDINGS.iter().filter(|b| b.after == Some(first)).find(matches))
            .or_else(|| BINDINGS.iter().filter(|b| b.after.is_none()).find(matches));
        match hit {
            Some(b) if input.repeat && !b.action.repeats() => Resolution::Swallow,
            Some(b) => Resolution::Run(b.action),
            None => {
                // A bare first key of a sequence that applies here: wait for
                // the second key. Nothing happens and nothing is drawn.
                let plain = !(input.ctrl || input.alt || input.shift || input.repeat);
                let starts = |p: PhysKey| {
                    BINDINGS.iter().any(|b| b.after == Some(p) && b.scope.allows(context))
                };
                match phys {
                    Some(p) if plain && named.is_none() && starts(p) => {
                        self.pending.set(Some(Pending { at: now, key: p, context }));
                        Resolution::Swallow
                    }
                    _ => Resolution::Ignore,
                }
            }
        }
    }
}

/// Keyboard state owned by one window: the match mode and the physical key
/// of the press Slint is about to deliver.
#[derive(Clone, Default)]
pub struct Keyboard {
    pub keymap: Keymap,
    pub physical: Rc<Cell<Option<PhysKey>>>,
}

/// A press described by a control-socket line, e.g. `Ctrl+KeyK`,
/// `Shift+KeyJ`, `KeyK text:л`, `Ctrl+K`, `Enter`, `j`.
#[derive(Clone, Debug, Default, Eq, PartialEq)]
pub struct SyntheticKey {
    pub text: slint::SharedString,
    pub physical: Option<PhysKey>,
    pub ctrl: bool,
    pub alt: bool,
    pub shift: bool,
}

impl SyntheticKey {
    pub fn parse(spec: &str) -> Result<Self, String> {
        let (chord, text_override) = match spec.trim().split_once(" text:") {
            Some((chord, text)) => (chord, Some(text)),
            None => (spec.trim(), None),
        };
        if chord.is_empty() {
            return Err("key requires a key name".into());
        }
        let mut key = SyntheticKey::default();
        let mut parts: Vec<&str> = chord.split('+').collect();
        // `Ctrl++` would be ambiguous; a lone `+` is the plus glyph.
        let name = if chord.ends_with("++") { "+" } else { parts.pop().unwrap_or_default() };
        for m in parts.iter().filter(|m| !m.is_empty()) {
            match *m {
                "Ctrl" => key.ctrl = true,
                "Alt" => key.alt = true,
                "Shift" => key.shift = true,
                other => return Err(format!("unknown modifier {other}")),
            }
        }
        if let Some(named) = Named::from_name(name) {
            key.text = named.text();
        } else if let Some(phys) = PhysKey::from_code(name) {
            key.physical = Some(phys);
            key.text = phys.us_text(key.shift).into();
        } else if name.chars().count() == 1 {
            key.text = name.into();
        } else {
            return Err(format!("unknown key {name}"));
        }
        if let Some(text) = text_override {
            key.text = text.into();
        }
        Ok(key)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn input(text: &str, physical: Option<PhysKey>) -> KeyInput {
        KeyInput { text: text.into(), physical, ..Default::default() }
    }
    fn ctrl(mut i: KeyInput) -> KeyInput {
        i.ctrl = true;
        i
    }
    fn named(k: slint::platform::Key) -> KeyInput {
        input(&slint::SharedString::from(k), None)
    }
    const LIBRARY: Context = Context { library: true, grid: false, queue: false, search_focused: false, view: 0 };
    const GRID: Context = Context { library: true, grid: true, queue: false, search_focused: false, view: 1 };
    const QUEUE: Context = Context { library: false, grid: false, queue: true, search_focused: false, view: 3 };
    const NOW_PLAYING: Context = Context { library: false, grid: false, queue: false, search_focused: false, view: 4 };
    const SEARCH: Context = Context { library: true, grid: false, queue: false, search_focused: true, view: 0 };
    fn physical() -> Keymap { Keymap::new(MatchMode::Physical) }
    fn logical() -> Keymap { Keymap::new(MatchMode::Logical) }
    fn now() -> Instant { Instant::now() }

    #[test]
    fn physical_mode_matches_the_key_position_on_any_layout() {
        for text in ["k", "K", "л", "Л"] {
            assert_eq!(
                physical().resolve(&ctrl(input(text, Some(PhysKey::K))), QUEUE, now()),
                Resolution::Run(Action::FocusSearch),
                "Ctrl+{text}"
            );
        }
        assert_eq!(
            physical().resolve(&ctrl(input("ф", Some(PhysKey::A))), LIBRARY, now()),
            Resolution::Run(Action::SelectAll)
        );
        // Russian `.` sits on the physical Slash key.
        assert_eq!(
            physical().resolve(&input(".", Some(PhysKey::Slash)), LIBRARY, now()),
            Resolution::Run(Action::FocusSearch)
        );
    }

    #[test]
    fn a_known_physical_key_is_never_reinterpreted_by_its_text() {
        // The `/` glyph is the one exception, as in 0.5: Russian layouts
        // type it with Shift+Backslash, and it still opens search.
        let mut ru_slash = input("/", Some(PhysKey::Other));
        ru_slash.shift = true;
        assert_eq!(physical().resolve(&ru_slash, LIBRARY, now()), Resolution::Run(Action::FocusSearch));
        assert_eq!(logical().resolve(&ru_slash, LIBRARY, now()), Resolution::Run(Action::FocusSearch));
        // The J key typing `k` (another layout) is not Ctrl+K.
        assert_eq!(physical().resolve(&ctrl(input("k", Some(PhysKey::J))), LIBRARY, now()), Resolution::Ignore);
    }

    #[test]
    fn without_a_physical_code_the_logical_text_is_used() {
        assert_eq!(
            physical().resolve(&ctrl(input("k", None)), LIBRARY, now()),
            Resolution::Run(Action::FocusSearch)
        );
        assert_eq!(physical().resolve(&ctrl(input("л", None)), LIBRARY, now()), Resolution::Ignore);
    }

    #[test]
    fn logical_mode_ignores_the_physical_code() {
        assert_eq!(
            logical().resolve(&ctrl(input("k", Some(PhysKey::V))), LIBRARY, now()),
            Resolution::Run(Action::FocusSearch)
        );
        assert_eq!(logical().resolve(&ctrl(input("л", Some(PhysKey::K))), LIBRARY, now()), Resolution::Ignore);
    }

    #[test]
    fn caps_lock_and_shift_follow_the_modifier_not_the_case() {
        // Caps Lock: upper-case text, no Shift.
        assert_eq!(
            logical().resolve(&ctrl(input("K", None)), LIBRARY, now()),
            Resolution::Run(Action::FocusSearch)
        );
        assert_eq!(
            physical().resolve(&input("/", Some(PhysKey::Slash)), LIBRARY, now()),
            Resolution::Run(Action::FocusSearch)
        );
        // Shift+Slash types `?` on US: not search, as in 0.5.
        let mut question = input("?", Some(PhysKey::Slash));
        question.shift = true;
        assert_eq!(physical().resolve(&question, LIBRARY, now()), Resolution::Ignore);
    }

    #[test]
    fn contexts_match_the_0_5_shortcuts() {
        let up = named(slint::platform::Key::UpArrow);
        let left = named(slint::platform::Key::LeftArrow);
        let enter = named(slint::platform::Key::Return);
        let space = input(" ", None);
        assert_eq!(physical().resolve(&up, LIBRARY, now()), Resolution::Run(Action::CursorUp));
        assert_eq!(physical().resolve(&up, NOW_PLAYING, now()), Resolution::Ignore);
        assert_eq!(physical().resolve(&left, LIBRARY, now()), Resolution::Ignore);
        assert_eq!(physical().resolve(&left, GRID, now()), Resolution::Run(Action::CursorLeft));
        assert_eq!(physical().resolve(&enter, NOW_PLAYING, now()), Resolution::Ignore);
        assert_eq!(physical().resolve(&enter, LIBRARY, now()), Resolution::Run(Action::Activate));
        assert_eq!(physical().resolve(&space, QUEUE, now()), Resolution::Run(Action::TogglePlay));
        assert_eq!(physical().resolve(&space, SEARCH, now()), Resolution::Ignore);
        assert_eq!(
            physical().resolve(&input("/", Some(PhysKey::Slash)), SEARCH, now()),
            Resolution::Ignore
        );
        assert_eq!(
            physical().resolve(&ctrl(input("a", Some(PhysKey::A))), QUEUE, now()),
            Resolution::Ignore,
            "Select all is Library-only"
        );
        let mut alt_left = left.clone();
        alt_left.alt = true;
        assert_eq!(physical().resolve(&alt_left, GRID, now()), Resolution::Run(Action::Back));
        assert_eq!(
            physical().resolve(&named(slint::platform::Key::Escape), QUEUE, now()),
            Resolution::Run(Action::Dismiss)
        );
        // Letter navigation: Library and the Queue screen, not Now Playing.
        assert_eq!(physical().resolve(&input("j", Some(PhysKey::J)), NOW_PLAYING, now()), Resolution::Ignore);
        assert_eq!(physical().resolve(&left, QUEUE, now()), Resolution::Ignore, "no columns in the queue");
    }

    #[test]
    fn held_keys_repeat_movement_only() {
        let mut down = named(slint::platform::Key::DownArrow);
        down.repeat = true;
        assert_eq!(physical().resolve(&down, LIBRARY, now()), Resolution::Run(Action::CursorDown));
        let mut space = input(" ", None);
        space.repeat = true;
        assert_eq!(physical().resolve(&space, LIBRARY, now()), Resolution::Swallow);
        let mut esc = named(slint::platform::Key::Escape);
        esc.repeat = true;
        assert_eq!(physical().resolve(&esc, LIBRARY, now()), Resolution::Swallow);
    }

    #[test]
    fn bindings_are_not_shadowed() {
        // Every binding must be reachable: no earlier binding with the same
        // key covers all of its modifiers and contexts.
        for (i, b) in BINDINGS.iter().enumerate() {
            let shadowed = BINDINGS[..i].iter().any(|e| {
                let covers = |outer: Mod, inner: Mod| outer == Mod::Any || outer == inner;
                e.key == b.key
                    && e.after == b.after
                    && covers(e.ctrl, b.ctrl)
                    && covers(e.alt, b.alt)
                    && covers(e.shift, b.shift)
                    && (e.scope == Scope::Global || e.scope == b.scope)
            });
            assert!(!shadowed, "binding {i} ({:?}) is unreachable", b.action);
        }
    }

    #[test]
    fn socket_key_spellings() {
        let k = SyntheticKey::parse("Ctrl+KeyK").unwrap();
        assert_eq!((k.physical, k.ctrl, k.text.as_str()), (Some(PhysKey::K), true, "k"));
        let k = SyntheticKey::parse("KeyK text:л").unwrap();
        assert_eq!((k.physical, k.text.as_str()), (Some(PhysKey::K), "л"));
        let k = SyntheticKey::parse("Shift+KeyJ").unwrap();
        assert_eq!((k.shift, k.text.as_str()), (true, "J"));
        let k = SyntheticKey::parse("Shift+Slash").unwrap();
        assert_eq!(k.text.as_str(), "?");
        // 0.5 spellings keep working (logical, no physical code).
        let k = SyntheticKey::parse("Ctrl+K").unwrap();
        assert_eq!((k.physical, k.ctrl, k.text.as_str()), (None, true, "K"));
        assert_eq!(SyntheticKey::parse("Enter").unwrap().text, slint::SharedString::from(slint::platform::Key::Return));
        assert_eq!(SyntheticKey::parse("Space").unwrap().text.as_str(), " ");
        assert_eq!(SyntheticKey::parse("л").unwrap().text.as_str(), "л");
        assert_eq!(SyntheticKey::parse("Ctrl++").unwrap().text.as_str(), "+");
        assert!(SyntheticKey::parse("Hyper+KeyK").is_err());
        assert!(SyntheticKey::parse("KeyKK").is_err());
        assert!(SyntheticKey::parse("").is_err());
    }

    fn letter(text: &str, key: PhysKey) -> KeyInput {
        input(text, Some(key))
    }

    #[test]
    fn letter_navigation_on_both_layouts_and_with_caps_lock() {
        let map = physical();
        // US, Russian (о/л/р/д on J/K/H/L) and Caps Lock (upper case, no Shift).
        for (j, k, h, l) in [("j", "k", "h", "l"), ("о", "л", "р", "д"), ("J", "K", "H", "L")] {
            assert_eq!(map.resolve(&letter(j, PhysKey::J), LIBRARY, now()), Resolution::Run(Action::CursorDown));
            assert_eq!(map.resolve(&letter(k, PhysKey::K), LIBRARY, now()), Resolution::Run(Action::CursorUp));
            assert_eq!(map.resolve(&letter(h, PhysKey::H), GRID, now()), Resolution::Run(Action::CursorLeft));
            assert_eq!(map.resolve(&letter(l, PhysKey::L), GRID, now()), Resolution::Run(Action::CursorRight));
            // h/l only mean something in the grid.
            assert_eq!(map.resolve(&letter(h, PhysKey::H), LIBRARY, now()), Resolution::Ignore);
        }
        // Shift+J/K are Queue moves only, never cursor keys.
        let mut shift_j = letter("J", PhysKey::J);
        shift_j.shift = true;
        assert_eq!(map.resolve(&shift_j, LIBRARY, now()), Resolution::Ignore);
        assert_eq!(map.resolve(&shift_j, GRID, now()), Resolution::Ignore);
        // Held j repeats.
        let mut held = letter("j", PhysKey::J);
        held.repeat = true;
        assert_eq!(map.resolve(&held, LIBRARY, now()), Resolution::Run(Action::CursorDown));
    }

    #[test]
    fn home_end_and_shift_g() {
        let map = physical();
        assert_eq!(map.resolve(&named(slint::platform::Key::Home), LIBRARY, now()), Resolution::Run(Action::CursorFirst));
        assert_eq!(map.resolve(&named(slint::platform::Key::End), GRID, now()), Resolution::Run(Action::CursorLast));
        assert_eq!(map.resolve(&named(slint::platform::Key::Home), NOW_PLAYING, now()), Resolution::Ignore);
        let mut shift_g = letter("П", PhysKey::G);
        shift_g.shift = true;
        assert_eq!(map.resolve(&shift_g, LIBRARY, now()), Resolution::Run(Action::CursorLast));
        // Caps Lock `G` without Shift is the prefix, not "last".
        assert_eq!(map.resolve(&letter("G", PhysKey::G), LIBRARY, now()), Resolution::Swallow);
    }

    #[test]
    fn g_g_is_a_short_sequence_without_a_mode() {
        let map = physical();
        let t = Instant::now();
        let g = letter("п", PhysKey::G);
        assert_eq!(map.resolve(&g, LIBRARY, t), Resolution::Swallow, "first g waits");
        assert_eq!(
            map.resolve(&g, LIBRARY, t + Duration::from_millis(999)),
            Resolution::Run(Action::CursorFirst)
        );
        // Too slow: the second g starts a new sequence instead.
        assert_eq!(map.resolve(&g, LIBRARY, t), Resolution::Swallow);
        assert_eq!(map.resolve(&g, LIBRARY, t + Duration::from_millis(1001)), Resolution::Swallow);
        assert_eq!(map.resolve(&g, LIBRARY, t + Duration::from_millis(1500)), Resolution::Run(Action::CursorFirst));
        // Another key after g is handled as usual, not swallowed.
        assert_eq!(map.resolve(&g, LIBRARY, t), Resolution::Swallow);
        assert_eq!(map.resolve(&letter("j", PhysKey::J), LIBRARY, t), Resolution::Run(Action::CursorDown));
        assert_eq!(map.resolve(&g, LIBRARY, t), Resolution::Swallow, "prefix was cleared");
        assert_eq!(
            map.resolve(&named(slint::platform::Key::Escape), LIBRARY, t),
            Resolution::Run(Action::Dismiss)
        );
        assert_eq!(map.resolve(&g, LIBRARY, t), Resolution::Swallow, "Esc cleared it too");
        // A held g never completes the sequence.
        let mut held = g.clone();
        held.repeat = true;
        assert_eq!(map.resolve(&held, LIBRARY, t), Resolution::Swallow);
        assert_eq!(map.resolve(&g, LIBRARY, t), Resolution::Swallow, "repeat consumed the prefix");
        // Outside the lists (Now Playing) g means nothing and does not wait.
        let fresh = physical();
        assert_eq!(fresh.resolve(&g, NOW_PLAYING, t), Resolution::Ignore);
        assert_eq!(fresh.resolve(&g, NOW_PLAYING, t), Resolution::Ignore);
        // Ctrl+G is not a prefix.
        assert_eq!(fresh.resolve(&ctrl(g.clone()), LIBRARY, t), Resolution::Ignore);
        assert_eq!(fresh.resolve(&g, LIBRARY, t), Resolution::Swallow);
    }

    #[test]
    fn next_and_previous_track() {
        let map = physical();
        for ctx in [LIBRARY, QUEUE] {
            assert_eq!(map.resolve(&letter("т", PhysKey::N), ctx, now()), Resolution::Run(Action::NextTrack));
            let mut shift_n = letter("Т", PhysKey::N);
            shift_n.shift = true;
            assert_eq!(map.resolve(&shift_n, ctx, now()), Resolution::Run(Action::PreviousTrack));
        }
        // Caps Lock N (no Shift) is still "next".
        assert_eq!(map.resolve(&letter("N", PhysKey::N), LIBRARY, now()), Resolution::Run(Action::NextTrack));
        // Held n does not skip through the queue.
        let mut held = letter("n", PhysKey::N);
        held.repeat = true;
        assert_eq!(map.resolve(&held, LIBRARY, now()), Resolution::Swallow);
        // In the search field n is text (TextInput eats it first; the table
        // agrees even if it got there).
        assert_eq!(map.resolve(&letter("n", PhysKey::N), SEARCH, now()), Resolution::Ignore);
    }

    #[test]
    fn a_pending_g_is_cancelled_by_clicks_focus_loss_and_view_changes() {
        let map = physical();
        let t = Instant::now();
        let g = letter("g", PhysKey::G);
        // Interrupt (click, touch, window focus lost) between the two g.
        assert_eq!(map.resolve(&g, LIBRARY, t), Resolution::Swallow);
        map.clone().interrupt(); // a clone, as the winit adapter holds one
        assert_eq!(map.resolve(&g, LIBRARY, t), Resolution::Swallow, "second g starts over");
        assert_eq!(map.resolve(&g, LIBRARY, t), Resolution::Run(Action::CursorFirst));
        // Another view (Tracks -> Albums, an album opened): no jump there.
        let albums = Context { view: 2, ..GRID };
        assert_eq!(map.resolve(&g, LIBRARY, t), Resolution::Swallow);
        assert_eq!(map.resolve(&g, albums, t), Resolution::Swallow, "starts over in the new view");
        assert_eq!(map.resolve(&g, albums, t), Resolution::Run(Action::CursorFirst));
        // Search focus changes the context too.
        assert_eq!(map.resolve(&g, LIBRARY, t), Resolution::Swallow);
        assert_eq!(map.resolve(&g, SEARCH, t), Resolution::Swallow, "no jump across search focus");
        assert_eq!(map.resolve(&g, LIBRARY, t), Resolution::Swallow, "nor back");
        assert_eq!(map.resolve(&g, LIBRARY, t), Resolution::Run(Action::CursorFirst));
    }

    #[test]
    fn queue_screen_navigation_on_both_layouts() {
        let map = physical();
        let t = Instant::now();
        // US, Russian and Caps Lock: j/k move the cursor, not playback.
        for (j, k) in [("j", "k"), ("о", "л"), ("J", "K")] {
            assert_eq!(map.resolve(&letter(j, PhysKey::J), QUEUE, t), Resolution::Run(Action::CursorDown));
            assert_eq!(map.resolve(&letter(k, PhysKey::K), QUEUE, t), Resolution::Run(Action::CursorUp));
        }
        for (key, action) in [
            (slint::platform::Key::UpArrow, Action::CursorUp),
            (slint::platform::Key::DownArrow, Action::CursorDown),
            (slint::platform::Key::Home, Action::CursorFirst),
            (slint::platform::Key::End, Action::CursorLast),
            (slint::platform::Key::Return, Action::Activate),
        ] {
            assert_eq!(map.resolve(&named(key), QUEUE, t), Resolution::Run(action), "{action:?}");
        }
        let g = letter("п", PhysKey::G);
        assert_eq!(map.resolve(&g, QUEUE, t), Resolution::Swallow);
        assert_eq!(map.resolve(&g, QUEUE, t), Resolution::Run(Action::CursorFirst));
        let mut shift_g = letter("П", PhysKey::G);
        shift_g.shift = true;
        assert_eq!(map.resolve(&shift_g, QUEUE, t), Resolution::Run(Action::CursorLast));
        // n/N keep switching the playing track.
        assert_eq!(map.resolve(&letter("n", PhysKey::N), QUEUE, t), Resolution::Run(Action::NextTrack));
        // Held j repeats on the Queue screen too.
        let mut held = letter("о", PhysKey::J);
        held.repeat = true;
        assert_eq!(map.resolve(&held, QUEUE, t), Resolution::Run(Action::CursorDown));
    }

    #[test]
    fn shift_j_k_move_queue_items_once_per_press() {
        let map = physical();
        // US upper case, Russian upper case, and Caps Lock + Shift (lower).
        for (j, k) in [("J", "K"), ("О", "Л"), ("j", "k")] {
            let mut down = letter(j, PhysKey::J);
            down.shift = true;
            let mut up = letter(k, PhysKey::K);
            up.shift = true;
            assert_eq!(map.resolve(&down, QUEUE, now()), Resolution::Run(Action::MoveItemDown));
            assert_eq!(map.resolve(&up, QUEUE, now()), Resolution::Run(Action::MoveItemUp));
            // Only on the Queue screen.
            for ctx in [LIBRARY, GRID, NOW_PLAYING] {
                assert_eq!(map.resolve(&down, ctx, now()), Resolution::Ignore);
                assert_eq!(map.resolve(&up, ctx, now()), Resolution::Ignore);
            }
            // A held Shift+J moves one row, not a burst of stale moves.
            down.repeat = true;
            assert_eq!(map.resolve(&down, QUEUE, now()), Resolution::Swallow);
        }
        // Ctrl+Shift+K is still search, not a move.
        let mut ctrl_shift_k = ctrl(letter("K", PhysKey::K));
        ctrl_shift_k.shift = true;
        assert_eq!(map.resolve(&ctrl_shift_k, QUEUE, now()), Resolution::Run(Action::FocusSearch));
        // Logical mode: the typed letter decides.
        let mut logical_j = letter("J", PhysKey::K);
        logical_j.shift = true;
        assert_eq!(logical().resolve(&logical_j, QUEUE, now()), Resolution::Run(Action::MoveItemDown));
    }
}
