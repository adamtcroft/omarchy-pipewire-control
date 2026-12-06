import QtQuick
import Quickshell.Io

// ////////////////////////////////////////////////////////////////////////////
// Live PipeWire monitoring
//
// The shell loads one service for every bar instance to share. Keep one
// connection and error log even when the panel is closed or on several screens.
// ////////////////////////////////////////////////////////////////////////////

Item {
    id: root

    readonly property string helper: decodeURIComponent(Qt.resolvedUrl("monitor.py").toString().replace(/^file:\/\//, ""))
    property var audioGraphs: []
    property bool ready: false
    property bool recentError: false

    Process {
        id: monitor
        command: ["python3", "-B", root.helper]
        stdout: SplitParser {
            onRead: function(line) {
                let reading = JSON.parse(line)
                root.audioGraphs = reading.graphs
                root.ready = true
                if (reading.alert) {
                    root.recentError = true
                    alertTimer.restart()
                }
            }
        }
        stderr: SplitParser {
            onRead: function(line) { if (line.trim()) console.warn(line.trim()) }
        }
        onExited: {
            root.audioGraphs = []
            root.ready = false
        }
    }

    Timer { interval: 3000; running: !monitor.running; onTriggered: monitor.running = true }
    Timer { id: alertTimer; interval: 15000; onTriggered: root.recentError = false }
    Component.onCompleted: monitor.running = true
}
