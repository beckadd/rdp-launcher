import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Dialog {
    id: dlg
    title: "Add Account"
    modal: true
    anchors.centerIn: Overlay.overlay
    width: 440

    property bool cloudManuallyChanged: false

    onOpened: {
        upnField.text = ""
        cloudCombo.currentIndex = 0
        cloudManuallyChanged = false
        upnField.forceActiveFocus()
    }

    ColumnLayout {
        width: parent.width
        spacing: 12

        Label {
            text: "Sign in with your Entra ID account to discover workspaces and desktops."
            wrapMode: Text.WordWrap
            Layout.fillWidth: true
            opacity: 0.8
        }

        Label { text: "Account (UPN / Email)" }

        TextField {
            id: upnField
            Layout.fillWidth: true
            placeholderText: "user@example.mil"
            onTextChanged: {
                if (!dlg.cloudManuallyChanged && text.indexOf("@") !== -1) {
                    const guessed = ctrl.guessCloud(text)
                    for (let i = 0; i < ctrl.cloudChoices.length; i++) {
                        if (ctrl.cloudChoices[i].key === guessed) {
                            cloudCombo.currentIndex = i
                            break
                        }
                    }
                }
            }
            onAccepted: dlg.submit(true)
        }

        Label { text: "Azure Cloud" }

        ComboBox {
            id: cloudCombo
            Layout.fillWidth: true
            model: ctrl.cloudChoices
            textRole: "label"
            onActivated: {
                if (upnField.text.trim().length > 0) dlg.cloudManuallyChanged = true
            }
        }

        RowLayout {
            Layout.alignment: Qt.AlignRight
            spacing: 8

            Button {
                text: "Add Only"
                enabled: upnField.text.trim().length > 0
                onClicked: dlg.submit(false)
            }

            Button {
                text: "Sign In & Discover"
                highlighted: true
                enabled: upnField.text.trim().length > 0
                onClicked: dlg.submit(true)
            }
        }
    }

    function submit(signIn) {
        const upn = upnField.text.trim()
        if (!upn) return
        const idx = cloudCombo.currentIndex
        const cloudKey = (idx >= 0 && idx < ctrl.cloudChoices.length) ? ctrl.cloudChoices[idx].key : "commercial"
        dlg.close()
        ctrl.addAccount(upn, cloudKey, signIn)
    }
}
