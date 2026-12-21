mod runtime;
mod windows;

use runtime::RuntimeState;
use std::sync::Arc;
use tauri::Manager;
use tauri_plugin_global_shortcut::{
    Code, GlobalShortcutExt, Modifiers, ShortcutState,
};

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let runtime = runtime::create_state().expect("could not initialize runtime state");
    let setup_runtime = runtime.clone();

    tauri::Builder::default()
        .manage(runtime)
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            if let Err(error) = windows::focus_main(app) {
                eprintln!("Single-instance activation failed: {error}");
            }
        }))
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_autostart::init(
            tauri_plugin_autostart::MacosLauncher::LaunchAgent,
            None,
        ))
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(|app, shortcut, event| {
                    if event.state() == ShortcutState::Pressed
                        && shortcut.matches(Modifiers::CONTROL | Modifiers::SHIFT, Code::KeyU)
                    {
                        windows::shortcut_pressed(app);
                    }
                })
                .build(),
        )
        .invoke_handler(tauri::generate_handler![
            runtime::runtime_config,
            runtime::runtime_status,
            runtime::native_logs,
            windows::show_main,
            windows::toggle_hud,
            windows::set_autostart,
            windows::autostart_status,
            windows::native_notify,
        ])
        .setup(move |app| {
            runtime::start_sidecar(app.handle(), setup_runtime.clone())
                .map_err(|error| -> Box<dyn std::error::Error> { error.into() })?;
            windows::setup_tray(app.handle())?;

            match app.global_shortcut().register("Ctrl+Shift+U") {
                Ok(()) => {
                    app.state::<Arc<RuntimeState>>()
                        .shortcut_ready
                        .store(true, std::sync::atomic::Ordering::SeqCst);
                }
                Err(error) => {
                    // The rest of the shell remains usable if another application owns the key.
                    eprintln!("Ctrl+Shift+U could not be registered: {error}");
                }
            }
            Ok(())
        })
        .on_window_event(windows::handle_close)
        .build(tauri::generate_context!())
        .expect("error while building ULTRON ONE")
        .run(|app, event| {
            if let tauri::RunEvent::Exit = event {
                runtime::stop_from_app(app);
            }
        });
}
