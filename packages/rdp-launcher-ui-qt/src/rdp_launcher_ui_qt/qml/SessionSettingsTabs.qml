import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts

ColumnLayout {
    id: editor
    property string connectionKey: ""
    property var cfg: ctrl.getSettings(connectionKey)
    readonly property var clipboardValues: ["all", "remote", "local", "off"]
    readonly property var certModeValues: ["default", "tofu", "ignore"]

    function reload() {
        cfg = ctrl.getSettings(connectionKey)
    }

    Connections {
        target: ctrl
        function onSettingsChanged() { editor.reload() }
        function onHardwareChanged() { editor.reload() }
    }

    TabBar {
        id: tabs
        Layout.fillWidth: true
        TabButton { text: "Display" }
        TabButton { text: "Input & Clipboard" }
        TabButton { text: "Devices & Drives" }
    }

    StackLayout {
        Layout.fillWidth: true
        Layout.fillHeight: true
        currentIndex: tabs.currentIndex

        // 0: Display
        ScrollView {
            clip: true
            contentWidth: availableWidth

            ColumnLayout {
                width: parent.width
                spacing: 10

                RowLayout {
                    Layout.fillWidth: true
                    Label { text: "Display Scale (%)"; Layout.fillWidth: true }
                    SpinBox {
                        from: 100; to: 300; stepSize: 25
                        value: editor.cfg.scale || 175
                        onValueModified: ctrl.setSetting(editor.connectionKey, "scale", value)
                    }
                }

                CheckBox {
                    text: "Fullscreen (/f)"
                    checked: !!editor.cfg.fullscreen
                    onToggled: ctrl.setSetting(editor.connectionKey, "fullscreen", checked)
                }

                CheckBox {
                    text: "Multi-Monitor (/multimon:on)"
                    checked: !!editor.cfg.multimon
                    onToggled: ctrl.setSetting(editor.connectionKey, "multimon", checked)
                }

                CheckBox {
                    text: "Dynamic Resolution (+dynamic-resolution)"
                    checked: !!editor.cfg.dynamic_resolution
                    enabled: !editor.cfg.fullscreen && !editor.cfg.multimon
                    onToggled: ctrl.setSetting(editor.connectionKey, "dynamic_resolution", checked)
                }

                RowLayout {
                    Layout.fillWidth: true
                    Label { text: "Monitors (when Fullscreen or Multi-Monitor is enabled)"; font.bold: true; Layout.fillWidth: true }
                    Button { text: "Refresh"; onClicked: ctrl.refreshHardware() }
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    enabled: !!editor.cfg.fullscreen || !!editor.cfg.multimon

                    Label {
                        visible: ctrl.detectedMonitors.length === 0
                        text: "No monitors detected — FreeRDP will use its default."
                        opacity: 0.75
                    }

                    Repeater {
                        model: ctrl.detectedMonitors
                        delegate: CheckBox {
                            text: modelData.label + " (" + modelData.pos + ")"
                            checked: (editor.cfg.monitors || []).indexOf(modelData.id) !== -1
                            onToggled: ctrl.toggleMonitor(editor.connectionKey, modelData.id, checked)
                        }
                    }
                }
            }
        }

        // 1: Input & Clipboard
        ScrollView {
            clip: true
            contentWidth: availableWidth

            ColumnLayout {
                width: parent.width
                spacing: 10

                CheckBox {
                    text: "Grab Keyboard (forward Alt+Tab / Meta / Alt+F3 to remote)"
                    checked: !!editor.cfg.grab_keyboard
                    onToggled: ctrl.setSetting(editor.connectionKey, "grab_keyboard", checked)
                }

                CheckBox {
                    text: "Grab Mouse (+grab-mouse)"
                    checked: !!editor.cfg.grab_mouse
                    onToggled: ctrl.setSetting(editor.connectionKey, "grab_mouse", checked)
                }

                CheckBox {
                    text: "Use Local Mouse Scroll Direction"
                    checked: !!editor.cfg.local_scroll_direction
                    onToggled: ctrl.setSetting(editor.connectionKey, "local_scroll_direction", checked)
                }

                CheckBox {
                    text: "Enable FreeRDP Client Hotkeys (leave off so RShift+I types normally)"
                    checked: !!editor.cfg.sdl_hotkeys_enabled
                    onToggled: ctrl.setSetting(editor.connectionKey, "sdl_hotkeys_enabled", checked)
                }

                TextField {
                    Layout.fillWidth: true
                    visible: !!editor.cfg.sdl_hotkeys_enabled
                    placeholderText: "KMOD_RCTRL,KMOD_RALT"
                    text: editor.cfg.sdl_hotkey_mod || ""
                    onEditingFinished: ctrl.setSetting(editor.connectionKey, "sdl_hotkey_mod", text.trim())
                }

                RowLayout {
                    Layout.fillWidth: true
                    Label { text: "Clipboard Sharing"; Layout.fillWidth: true }
                    ComboBox {
                        model: ["Bidirectional (All)", "Local → Remote Only", "Remote → Local Only", "Disabled"]
                        currentIndex: Math.max(0, editor.clipboardValues.indexOf(editor.cfg.clipboard_mode || "all"))
                        onActivated: function(idx) {
                            ctrl.setSetting(editor.connectionKey, "clipboard_mode", editor.clipboardValues[idx])
                        }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    Label { text: "TLS Certificate Verification"; Layout.fillWidth: true }
                    ComboBox {
                        model: ["Strict (Default)", "Trust on First Use (/cert:tofu)", "Ignore Self-Signed (/cert:ignore)"]
                        currentIndex: Math.max(0, editor.certModeValues.indexOf(editor.cfg.cert_mode || "default"))
                        onActivated: function(idx) {
                            ctrl.setSetting(editor.connectionKey, "cert_mode", editor.certModeValues[idx])
                        }
                    }
                }
            }
        }

        // 2: Devices & Drives
        ScrollView {
            clip: true
            contentWidth: availableWidth

            ColumnLayout {
                width: parent.width
                spacing: 10

                Label { text: "Peripherals"; font.bold: true }

                CheckBox {
                    text: "Smartcard / CAC (/smartcard)"
                    checked: !!editor.cfg.smartcard
                    onToggled: ctrl.setSetting(editor.connectionKey, "smartcard", checked)
                }
                CheckBox {
                    text: "Audio Playback (/sound:sys:pulse)"
                    checked: !!editor.cfg.audio_output
                    onToggled: ctrl.setSetting(editor.connectionKey, "audio_output", checked)
                }
                CheckBox {
                    text: "Microphone (/microphone:sys:pulse)"
                    checked: !!editor.cfg.microphone
                    onToggled: ctrl.setSetting(editor.connectionKey, "microphone", checked)
                }
                CheckBox {
                    text: "Webcam — " + ctrl.cameraSummary
                    checked: !!editor.cfg.webcam
                    onToggled: ctrl.setSetting(editor.connectionKey, "webcam", checked)
                }
                CheckBox {
                    text: "Printers — " + ctrl.printerSummary
                    checked: !!editor.cfg.printers
                    onToggled: ctrl.setSetting(editor.connectionKey, "printers", checked)
                }

                RowLayout {
                    Layout.fillWidth: true
                    Label { text: "Shared Folders (/drive)"; font.bold: true; Layout.fillWidth: true }
                    Button { text: "Add Folder…"; onClicked: folderDialog.open() }
                }

                Repeater {
                    model: editor.cfg.shared_folders || []
                    delegate: RowLayout {
                        Layout.fillWidth: true
                        Label { text: modelData.name + " (" + modelData.path + ")"; Layout.fillWidth: true; elide: Text.ElideMiddle }
                        Button { text: "Remove"; onClicked: ctrl.removeSharedFolder(editor.connectionKey, modelData.path) }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    Label { text: "USB Device Passthrough (urbdrc)"; font.bold: true; Layout.fillWidth: true }
                    Button { text: "Refresh"; onClicked: ctrl.refreshHardware() }
                }

                Repeater {
                    model: ctrl.detectedUsbDevices
                    delegate: CheckBox {
                        text: modelData.label
                        checked: (editor.cfg.usb_devices || []).indexOf(modelData.vidPid) !== -1
                        onToggled: ctrl.toggleUsbId(editor.connectionKey, modelData.vidPid, checked)
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    TextField {
                        id: manualUsbField
                        Layout.fillWidth: true
                        placeholderText: "Add USB ID manually (e.g. 046d:c52b)"
                        onAccepted: {
                            ctrl.addUsbId(editor.connectionKey, text)
                            text = ""
                        }
                    }
                    Button {
                        text: "Add"
                        onClicked: {
                            ctrl.addUsbId(editor.connectionKey, manualUsbField.text)
                            manualUsbField.text = ""
                        }
                    }
                }
            }
        }
    }

    FolderDialog {
        id: folderDialog
        title: "Select Folder to Share"
        onAccepted: ctrl.addSharedFolder(editor.connectionKey, selectedFolder.toString())
    }
}
