import QtQuick

Item {
    id: root

    property real durationMs: 0
    property real positionMs: 0
    property real anchorMs: 0
    property real speed: 0 // playback speed in per mille (1000 = 1x)
    property bool canSeek: false
    property color fillStart: "#7c9cff"
    property color fillEnd: "#ff7ac6"

    property real valueMs: 0
    property bool dragging: false
    property real dragMs: 0
    property bool hovered: false

    signal seekRequested(real ms)
    signal interacted()

    readonly property bool hasDuration: durationMs > 0
    readonly property real shownMs: dragging ? dragMs : valueMs
    readonly property real ratio: hasDuration
        ? Math.max(0, Math.min(1, shownMs / durationMs))
        : 0

    implicitHeight: 26
    height: 26

    function updateValue() {
        if (!hasDuration) {
            valueMs = 0
            return
        }
        if (dragging)
            return
        var pos = positionMs + (Date.now() - anchorMs) * (speed / 1000.0)
        valueMs = Math.max(0, Math.min(durationMs, pos))
    }

    onDurationMsChanged: updateValue()
    onPositionMsChanged: updateValue()
    onAnchorMsChanged: updateValue()
    onSpeedChanged: updateValue()

    Component.onCompleted: updateValue()

    Timer {
        interval: 33
        repeat: true
        running: root.hasDuration && root.speed > 0 && !root.dragging
        onTriggered: root.updateValue()
    }

    Rectangle {
        id: track
        anchors.verticalCenter: parent.verticalCenter
        width: parent.width
        height: root.hovered && root.canSeek ? 9 : 6
        radius: height / 2
        color: Qt.rgba(1, 1, 1, 0.15)

        Behavior on height {
            NumberAnimation { duration: 120; easing.type: Easing.OutCubic }
        }

        Rectangle {
            id: fill
            width: Math.max(height, track.width * root.ratio)
            height: parent.height
            radius: height / 2
            visible: root.ratio > 0
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0.0; color: root.fillStart }
                GradientStop { position: 1.0; color: root.fillEnd }
            }
        }

        Rectangle {
            id: thumb
            width: root.dragging ? 18 : 13
            height: width
            radius: width / 2
            color: "#ffffff"
            border.color: Qt.rgba(0, 0, 0, 0.22)
            border.width: 1
            anchors.verticalCenter: parent.verticalCenter
            x: Math.max(0, Math.min(track.width - width, track.width * root.ratio - width / 2))
            opacity: root.canSeek ? (root.hovered || root.dragging ? 1 : 0.92) : 0
            visible: opacity > 0

            Behavior on width {
                NumberAnimation { duration: 100; easing.type: Easing.OutCubic }
            }
            Behavior on opacity {
                NumberAnimation { duration: 150 }
            }
        }
    }

    MouseArea {
        id: mouse
        anchors.fill: parent
        anchors.topMargin: -10
        anchors.bottomMargin: -10
        enabled: root.canSeek && root.hasDuration
        hoverEnabled: true
        preventStealing: true
        cursorShape: root.canSeek && root.hasDuration ? Qt.PointingHandCursor : Qt.ArrowCursor

        function msAt(x) {
            var r = Math.max(0, Math.min(1, x / width))
            return r * root.durationMs
        }

        onEntered: {
            root.hovered = true
            root.interacted()
        }
        onExited: root.hovered = false

        onPressed: function(mouseEvent) {
            root.interacted()
            root.dragging = true
            root.dragMs = msAt(mouseEvent.x)
        }
        onPositionChanged: function(mouseEvent) {
            root.interacted()
            if (root.dragging)
                root.dragMs = msAt(mouseEvent.x)
        }
        onReleased: function(mouseEvent) {
            if (!root.dragging)
                return
            var ms = msAt(mouseEvent.x)
            root.dragMs = ms
            root.dragging = false
            root.valueMs = ms
            root.seekRequested(ms)
        }
        onCanceled: root.dragging = false
    }
}
