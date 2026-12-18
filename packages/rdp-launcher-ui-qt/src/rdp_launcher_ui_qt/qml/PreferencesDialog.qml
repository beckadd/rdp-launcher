import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Dialog {
    id: dlg
    title: "Preferences"
    modal: true
    anchors.centerIn: Overlay.overlay
    width: 600
    height: 540
    standardButtons: Dialog.Close

    onOpened: sessionTabs.reload()

    ColumnLayout {
        anchors.fill: parent
        spacing: 12

        GroupBox {
            title: "AAD Authentication & Extra Arguments"
            Layout.fillWidth: true

            ColumnLayout {
                anchors.fill: parent
                spacing: 8

                RowLayout {
                    Layout.fillWidth: true
                    Label { text: "Auth Browser"; Layout.fillWidth: true }
                    ComboBox {
                        Layout.preferredWidth: 320
                        model: ctrl.browserChoices
                        textRole: "label"
                        currentIndex: {
                            for (let i = 0; i < ctrl.browserChoices.length; i++) {
                                if (ctrl.browserChoices[i].value === ctrl.browserMode) return i
                            }
                            return 0
                        }
                        onActivated: function(idx) {
                            if (idx >= 0 && idx < ctrl.browserChoices.length) {
                                ctrl.setBrowserMode(ctrl.browserChoices[idx].value)
                            }
                        }
                    }
                }

                TextField {
                    Layout.fillWidth: true
                    visible: ctrl.browserMode === "custom"
                    placeholderText: "Custom browser executable"
                    text: ctrl.customBrowser
                    onEditingFinished: ctrl.setCustomBrowser(text)
                }

                TextField {
                    Layout.fillWidth: true
                    placeholderText: "Extra FreeRDP arguments (shell-quoted)"
                    text: sessionTabs.cfg.extra_args || ""
                    onEditingFinished: ctrl.setSetting("", "extra_args", text)
                }
            }
        }

        SessionSettingsTabs {
            id: sessionTabs
            connectionKey: ""
            Layout.fillWidth: true
            Layout.fillHeight: true
        }
    }
}
