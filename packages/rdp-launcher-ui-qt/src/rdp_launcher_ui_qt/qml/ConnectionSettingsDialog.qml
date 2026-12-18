import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Dialog {
    id: dlg
    property string connectionKey: ""
    property string connectionTitle: ""
    property int overrideCount: ctrl.getOverrideCount(connectionKey)

    title: "Settings — " + connectionTitle
    modal: true
    anchors.centerIn: Overlay.overlay
    width: 600
    height: 540
    standardButtons: Dialog.Close

    function openFor(name, key) {
        connectionTitle = name
        connectionKey = key
        sessionTabs.reload()
        overrideCount = ctrl.getOverrideCount(key)
        open()
    }

    Connections {
        target: ctrl
        function onSettingsChanged() {
            if (dlg.connectionKey) {
                dlg.overrideCount = ctrl.getOverrideCount(dlg.connectionKey)
            }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 12

        RowLayout {
            Layout.fillWidth: true
            Label {
                text: dlg.overrideCount > 0
                    ? dlg.overrideCount + " custom setting(s) active for this desktop."
                    : "Currently inheriting all global preferences."
                Layout.fillWidth: true
                opacity: 0.8
            }
            Button {
                text: "Reset to Global Defaults"
                enabled: dlg.overrideCount > 0
                onClicked: ctrl.resetOverrides(dlg.connectionKey)
            }
        }

        TextField {
            Layout.fillWidth: true
            placeholderText: "Extra FreeRDP arguments for this desktop (shell-quoted)"
            text: sessionTabs.cfg.extra_args || ""
            onEditingFinished: ctrl.setSetting(dlg.connectionKey, "extra_args", text)
        }

        SessionSettingsTabs {
            id: sessionTabs
            connectionKey: dlg.connectionKey
            Layout.fillWidth: true
            Layout.fillHeight: true
        }
    }
}
