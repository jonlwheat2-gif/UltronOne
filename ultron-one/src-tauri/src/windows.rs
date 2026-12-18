use crate::runtime::{stop_from_app, RuntimeState};
use std::sync::Arc;
use tauri::{
    AppHandle, Emitter, Manager, WebviewUrl, WebviewWindow, WebviewWindowBuilder,
};
use tauri::{
    menu::{MenuBuilder, MenuItemBuilder},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
};
use tauri_plugin_autostart::ManagerExt;
use tauri_plugin_notification::NotificationExt;

pub fn focus_main(app: &AppHandle) -> Result<(), String> {
    if let Some(hud) = app.get_webview_window("hud") {
        let _ = hud.hide();
    }
    let window = app
        .get_webview_window("main")
        .ok_or_else(|| "The main window is not available".to_string())?;
    let _ = window.unminimize();
    window.show().map_err(|error| error.to_string())?;
    window.set_focus().map_err(|error| error.to_string())?;
    Ok(())
}

fn create_hud(app: &AppHandle) -> Result<WebviewWindow, String> {
    WebviewWindowBuilder::new(app, "hud", WebviewUrl::App("hud.html".into()))
        .title("ULTRON ONE · Floating Core")
        .inner_size(360.0, 480.0)
        .min_inner_size(280.0, 320.0)
        .center()
        .decorations(false)
        .transparent(true)
        .shadow(false)
        .always_on_top(true)
        .skip_taskbar(true)
        .resizable(true)
        .build()
        .map_err(|error| format!("Could not create the floating HUD: {error}"))
}

fn toggle_hud_window(app: &AppHandle) -> Result<bool, String> {
    if let Some(hud) = app.get_webview_window("hud") {
        let visible = hud.is_visible().unwrap_or(false);
        if visible {
            hud.hide().map_err(|error| error.to_string())?;
            Ok(false)
        } else {
            hud.show().map_err(|error| error.to_string())?;
            hud.set_focus().map_err(|error| error.to_string())?;
            Ok(true)
        }
    } else {
        create_hud(app)?;
        Ok(true)
    }
}

pub fn shortcut_pressed(app: &AppHandle) {
    let result = (|| -> Result<(), String> {
        if let Some(hud) = app.get_webview_window("hud") {
            if hud.is_visible().unwrap_or(false) {
                hud.hide().map_err(|error| error.to_string())?;
                focus_main(app)
            } else {
                hud.show().map_err(|error| error.to_string())?;
                hud.set_focus().map_err(|error| error.to_string())
            }
        } else {
            create_hud(app).map(|_| ())
        }
    })();
    if let Err(error) = result {
        eprintln!("Global shortcut failed: {error}");
        let _ = app.emit("ultron://native-error", error);
    }
}

#[tauri::command]
pub fn show_main(app: AppHandle) -> Result<(), String> {
    focus_main(&app)
}

#[tauri::command]
pub fn toggle_hud(app: AppHandle) -> Result<bool, String> {
    toggle_hud_window(&app)
}

#[tauri::command]
pub fn set_autostart(app: AppHandle, enabled: bool) -> Result<bool, String> {
    let manager = app.autolaunch();
    if enabled {
        manager.enable().map_err(|error| error.to_string())?;
    } else {
        manager.disable().map_err(|error| error.to_string())?;
    }
    manager.is_enabled().map_err(|error| error.to_string())
}

#[tauri::command]
pub fn autostart_status(app: AppHandle) -> Result<bool, String> {
    app.autolaunch().is_enabled().map_err(|error| error.to_string())
}

#[tauri::command]
pub fn native_notify(app: AppHandle, title: String, body: String) -> Result<(), String> {
    let title = title.trim();
    let body = body.trim();
    if title.is_empty() || title.chars().count() > 120 || body.chars().count() > 1_000 {
        return Err("Notification title/body is empty or too long.".into());
    }
    app.notification()
        .builder()
        .title(title)
        .body(body)
        .show()
        .map_err(|error| format!("Windows notification failed: {error}"))
}

pub fn setup_tray(app: &AppHandle) -> Result<(), Box<dyn std::error::Error>> {
    let open = MenuItemBuilder::with_id("open", "Open ULTRON ONE").build(app)?;
    let new_chat = MenuItemBuilder::with_id("new-chat", "New directive").build(app)?;
    let hud = MenuItemBuilder::with_id("hud", "Toggle floating HUD").build(app)?;
    let stop = MenuItemBuilder::with_id("stop", "Cancel active agent run").build(app)?;
    let quit = MenuItemBuilder::with_id("quit", "Quit ULTRON ONE").build(app)?;
    let menu = MenuBuilder::new(app)
        .items(&[&open, &new_chat, &hud, &stop])
        .separator()
        .items(&[&quit])
        .build()?;
    let icon = app
        .default_window_icon()
        .ok_or_else(|| std::io::Error::other("The application icon is unavailable"))?
        .clone();

    TrayIconBuilder::with_id("main-tray")
        .icon(icon)
        .tooltip("ULTRON ONE · Personal Agent OS")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "open" => {
                if let Err(error) = focus_main(app) {
                    eprintln!("Tray open failed: {error}");
                }
            }
            "new-chat" => {
                if let Err(error) = focus_main(app) {
                    eprintln!("Tray new-chat failed: {error}");
                }
                let _ = app.emit("ultron://new-chat", ());
            }
            "hud" => {
                if let Err(error) = toggle_hud_window(app) {
                    eprintln!("Tray HUD failed: {error}");
                }
            }
            "stop" => {
                let _ = app.emit("ultron://emergency-stop", ());
            }
            "quit" => {
                stop_from_app(app);
                app.exit(0);
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                if let Err(error) = focus_main(tray.app_handle()) {
                    eprintln!("Tray activation failed: {error}");
                }
            }
        })
        .build(app)?;

    app.state::<Arc<RuntimeState>>()
        .tray_ready
        .store(true, std::sync::atomic::Ordering::SeqCst);
    Ok(())
}

pub fn handle_close(window: &tauri::Window, event: &tauri::WindowEvent) {
    if let tauri::WindowEvent::CloseRequested { api, .. } = event {
        if matches!(window.label(), "main" | "hud") {
            api.prevent_close();
            let _ = window.hide();
        }
    }
}
