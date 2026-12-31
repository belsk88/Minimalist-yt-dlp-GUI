// Impede que uma janela de console apareça no Windows na versão final.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    minimalist_ytdlp_gui_lib::run()
}
