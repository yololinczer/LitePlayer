//! The only user of Slint's `unstable-winit-030` API.
//!
//! Slint 1.18 drops the physical key code when it turns a winit key event
//! into its own `KeyEvent`. A window event filter runs synchronously just
//! before that conversion, on the UI thread, so it can record the physical
//! key of the press Slint is about to deliver. The root focus scope reads
//! (and clears) it in the same call stack.
//!
//! If a Slint update changes this API, only this file breaks; deleting the
//! `install` call leaves the logical fallback working.

use super::{Keymap, PhysKey};
use slint::winit_030::winit::event::{ElementState, TouchPhase, WindowEvent};
use slint::winit_030::winit::keyboard::{KeyCode, PhysicalKey};
use slint::winit_030::{EventResult, WinitWindowAccessor};
use std::cell::Cell;
use std::rc::Rc;

/// Records the physical key of every press into `slot`, and cancels a
/// half-typed sequence (`g g`) on a click, a touch or focus loss. Never
/// consumes an event. A no-op for windows not backed by winit (the testing
/// backend).
pub fn install(window: &slint::Window, slot: Rc<Cell<Option<PhysKey>>>, keymap: Keymap) {
    window.on_winit_window_event(move |_, event| {
        if interrupts(event) {
            keymap.interrupt();
        }
        match event {
            WindowEvent::KeyboardInput { event, .. } if event.state == ElementState::Pressed => {
                slot.set(Some(match event.physical_key {
                    PhysicalKey::Code(code) => from_code(code),
                    PhysicalKey::Unidentified(_) => PhysKey::Other,
                }));
            }
            // An IME commit reaches Slint as key text without a key press;
            // it must not inherit the code of an earlier press.
            WindowEvent::Ime(_) => slot.set(None),
            _ => {}
        }
        EventResult::Propagate
    });
}

/// Pointer presses, touches and losing window focus break a key sequence.
fn interrupts(event: &WindowEvent) -> bool {
    match event {
        WindowEvent::MouseInput { state, .. } => *state == ElementState::Pressed,
        WindowEvent::Touch(touch) => touch.phase == TouchPhase::Started,
        WindowEvent::Focused(focused) => !focused,
        _ => false,
    }
}

fn from_code(code: KeyCode) -> PhysKey {
    use PhysKey as P;
    match code {
        KeyCode::KeyA => P::A,
        KeyCode::KeyB => P::B,
        KeyCode::KeyC => P::C,
        KeyCode::KeyD => P::D,
        KeyCode::KeyE => P::E,
        KeyCode::KeyF => P::F,
        KeyCode::KeyG => P::G,
        KeyCode::KeyH => P::H,
        KeyCode::KeyI => P::I,
        KeyCode::KeyJ => P::J,
        KeyCode::KeyK => P::K,
        KeyCode::KeyL => P::L,
        KeyCode::KeyM => P::M,
        KeyCode::KeyN => P::N,
        KeyCode::KeyO => P::O,
        KeyCode::KeyP => P::P,
        KeyCode::KeyQ => P::Q,
        KeyCode::KeyR => P::R,
        KeyCode::KeyS => P::S,
        KeyCode::KeyT => P::T,
        KeyCode::KeyU => P::U,
        KeyCode::KeyV => P::V,
        KeyCode::KeyW => P::W,
        KeyCode::KeyX => P::X,
        KeyCode::KeyY => P::Y,
        KeyCode::KeyZ => P::Z,
        KeyCode::Slash => P::Slash,
        _ => P::Other,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use slint::winit_030::winit::event::{DeviceId, MouseButton};

    #[test]
    fn clicks_and_focus_loss_interrupt_sequences() {
        let click = |state| WindowEvent::MouseInput {
            device_id: DeviceId::dummy(),
            state,
            button: MouseButton::Left,
        };
        assert!(interrupts(&click(ElementState::Pressed)));
        assert!(!interrupts(&click(ElementState::Released)));
        assert!(interrupts(&WindowEvent::Focused(false)));
        assert!(!interrupts(&WindowEvent::Focused(true)));
        assert!(!interrupts(&WindowEvent::Ime(slint::winit_030::winit::event::Ime::Enabled)));
    }
}
