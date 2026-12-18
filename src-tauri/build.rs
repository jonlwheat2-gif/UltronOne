const COMMANDS: &[&str] = &[
    "runtime_config",
    "runtime_status",
    "native_logs",
    "show_main",
    "toggle_hud",
    "set_autostart",
    "autostart_status",
    "native_notify",
];

fn main() {
    tauri_build::try_build(
        tauri_build::Attributes::new().app_manifest(
            tauri_build::AppManifest::new().commands(COMMANDS),
        ),
    )
    .expect("failed to build the ULTRON ONE Tauri application manifest");
}
