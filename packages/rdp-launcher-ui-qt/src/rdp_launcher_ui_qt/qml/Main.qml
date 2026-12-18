import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts

ApplicationWindow {
    id: root
    title: "RDP Launcher"
    width: 720
    height: 640
    visible: true

    property string toastMsg: ""

    Connections {
        target: ctrl
        function onToastRequested(msg) {
            root.toastMsg = msg
            toastTimer.restart()
        }
    }

    Timer {
        id: toastTimer
        interval: 4000
        onTriggered: root.toastMsg = ""
    }

    header: ColumnLayout {
        spacing: 0

        ToolBar {
            Layout.fillWidth: true

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 8
                anchors.rightMargin: 8
                spacing: 6

                ToolButton {
                    text: "Refresh"
                    enabled: ctrl.accounts.length > 0 && !ctrl.busy && !ctrl.running
                    onClicked: ctrl.refreshAccount(false)
                }

                ToolButton {
                    text: "Add .rdpw"
                    onClicked: rdpFileDialog.open()
                }

                Item { Layout.fillWidth: true }

                ComboBox {
                    id: accountCombo
                    Layout.preferredWidth: 260
                    visible: ctrl.accounts.length > 0
                    model: ctrl.accounts
                    textRole: "upn"
                    currentIndex: {
                        for (let i = 0; i < ctrl.accounts.length; i++) {
                            if (ctrl.accounts[i].upn === ctrl.selectedAccount) return i
                        }
                        return 0
                    }
                    onActivated: function(idx) {
                        if (idx >= 0 && idx < ctrl.accounts.length) {
                            ctrl.selectAccount(ctrl.accounts[idx].upn)
                        }
                    }
                }

                ToolButton {
                    text: "+"
                    ToolTip.visible: hovered
                    ToolTip.text: "Add Account"
                    onClicked: addAccountDialog.open()
                }

                ToolButton {
                    text: "Remove"
                    visible: ctrl.accounts.length > 0
                    enabled: !ctrl.busy && !ctrl.running
                    onClicked: ctrl.removeCurrentAccount()
                }

                Item { Layout.fillWidth: true }

                ToolButton {
                    text: "Preferences"
                    onClicked: {
                        ctrl.refreshHardware()
                        preferencesDialog.open()
                    }
                }
            }
        }

        // Active session banner
        Rectangle {
            Layout.fillWidth: true
            height: ctrl.running ? 42 : 0
            visible: ctrl.running
            color: palette.highlight

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 12
                anchors.rightMargin: 12

                Label {
                    text: ctrl.activeSessionTitle
                    color: palette.highlightedText
                    font.bold: true
                    Layout.fillWidth: true
                }

                Button {
                    text: "Disconnect"
                    onClicked: ctrl.disconnectSession()
                }
            }
        }
    }

    // Empty state vs Main list
    StackLayout {
        anchors.fill: parent
        anchors.margins: 16
        currentIndex: (ctrl.accounts.length === 0 && ctrl.localFiles.length === 0) ? 0 : 1

        // 0: Empty state
        ColumnLayout {
            Layout.alignment: Qt.AlignCenter
            spacing: 12

            Label {
                text: "Connect to Azure Virtual Desktop"
                font.pointSize: 16
                font.bold: true
                Layout.alignment: Qt.AlignHCenter
            }

            Label {
                text: "Sign in with an Entra ID account to enumerate your desktops, or open a local .rdpw file."
                wrapMode: Text.WordWrap
                horizontalAlignment: Text.AlignHCenter
                Layout.maximumWidth: 420
                Layout.alignment: Qt.AlignHCenter
            }

            RowLayout {
                Layout.alignment: Qt.AlignHCenter
                spacing: 12

                Button {
                    text: "Sign In to AVD"
                    highlighted: true
                    onClicked: addAccountDialog.open()
                }

                Button {
                    text: "Open .rdpw File"
                    onClicked: rdpFileDialog.open()
                }
            }
        }

        // 1: Main content
        ScrollView {
            clip: true
            contentWidth: availableWidth

            ColumnLayout {
                width: parent.width
                spacing: 14

                // Account sign-in / refresh prompt when needed
                Frame {
                    Layout.fillWidth: true
                    visible: ctrl.accounts.length > 0 && (!ctrl.hasToken || ctrl.avdResources.length === 0)

                    RowLayout {
                        anchors.fill: parent
                        spacing: 12

                        ColumnLayout {
                            Layout.fillWidth: true
                            Label {
                                text: !ctrl.hasToken ? "Sign in to enumerate AVD desktops" : "No AVD desktops discovered yet"
                                font.bold: true
                            }
                            Label {
                                text: !ctrl.hasToken
                                    ? "Authenticates via your browser and stores the token in the OS keyring."
                                    : "Click Refresh to query your AVD workspaces."
                                opacity: 0.75
                                wrapMode: Text.WordWrap
                                Layout.fillWidth: true
                            }
                        }

                        Button {
                            text: !ctrl.hasToken ? "Sign In" : "Refresh"
                            highlighted: true
                            enabled: !ctrl.busy && !ctrl.running
                            onClicked: ctrl.refreshAccount(!ctrl.hasToken)
                        }
                    }
                }

                // AVD Resources
                Label {
                    text: ctrl.selectedAccount + " — " + ctrl.selectedCloudLabel
                    font.bold: true
                    visible: ctrl.avdResources.length > 0
                }

                Repeater {
                    model: ctrl.avdResources
                    delegate: Frame {
                        Layout.fillWidth: true

                        RowLayout {
                            anchors.fill: parent
                            spacing: 10

                            ColumnLayout {
                                Layout.fillWidth: true
                                Label {
                                    text: modelData.title
                                    font.bold: true
                                }
                                Label {
                                    text: modelData.workspace + " • " + modelData.resourceType
                                        + (modelData.hasOverrides ? " • Custom settings" : "")
                                    opacity: 0.75
                                    font.pointSize: 9
                                }
                            }

                            Button {
                                text: "Settings"
                                onClicked: {
                                    ctrl.refreshHardware()
                                    connSettingsDialog.openFor(modelData.title, modelData.connectionKey)
                                }
                            }

                            Button {
                                text: "Connect"
                                highlighted: true
                                enabled: !ctrl.busy && !ctrl.running
                                onClicked: ctrl.connectAvd(modelData.resourceId)
                            }
                        }
                    }
                }

                // Local RDP Files
                Label {
                    text: "Local RDP Files"
                    font.bold: true
                    visible: ctrl.localFiles.length > 0
                }

                Repeater {
                    model: ctrl.localFiles
                    delegate: Frame {
                        Layout.fillWidth: true

                        RowLayout {
                            anchors.fill: parent
                            spacing: 10

                            ColumnLayout {
                                Layout.fillWidth: true
                                Label {
                                    text: modelData.title
                                    font.bold: true
                                }
                                Label {
                                    text: modelData.fileName + (modelData.hasOverrides ? " • Custom settings" : "")
                                    opacity: 0.75
                                    font.pointSize: 9
                                }
                            }

                            Button {
                                text: "Settings"
                                onClicked: {
                                    ctrl.refreshHardware()
                                    connSettingsDialog.openFor(modelData.title, modelData.connectionKey)
                                }
                            }

                            Button {
                                text: "Connect"
                                highlighted: true
                                enabled: !ctrl.busy && !ctrl.running && ctrl.accounts.length > 0
                                onClicked: ctrl.connectLocal(modelData.title, modelData.path)
                            }

                            Button {
                                text: "Remove"
                                onClicked: ctrl.removeLocalRdp(modelData.path)
                            }
                        }
                    }
                }

                // Status & collapsible Session Output
                Label {
                    text: ctrl.statusText
                    visible: ctrl.statusText.length > 0
                    opacity: 0.75
                }

                CheckBox {
                    id: showLogCheck
                    text: "Session Output"
                }

                ScrollView {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 160
                    visible: showLogCheck.checked

                    TextArea {
                        readOnly: true
                        wrapMode: TextEdit.Wrap
                        font.family: "monospace"
                        text: ctrl.logText
                    }
                }
            }
        }
    }

    footer: Rectangle {
        height: root.toastMsg.length > 0 ? 36 : 0
        visible: root.toastMsg.length > 0
        color: palette.mid

        Label {
            anchors.centerIn: parent
            text: root.toastMsg
        }
    }

    FileDialog {
        id: rdpFileDialog
        title: "Select RDP File"
        nameFilters: ["RDP Files (*.rdpw *.rdp)"]
        onAccepted: ctrl.addLocalRdp(selectedFile.toString())
    }

    AddAccountDialog {
        id: addAccountDialog
    }

    PreferencesDialog {
        id: preferencesDialog
    }

    ConnectionSettingsDialog {
        id: connSettingsDialog
    }
}
