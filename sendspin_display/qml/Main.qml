import QtQuick
import QtQuick.Window
import QtQuick.Layouts
import QtQuick.Shapes

Window {
    id: root

    visible: true
    title: "Sendspin"
    width: initialWidth
    height: initialHeight
    minimumWidth: 480
    minimumHeight: 360
    visibility: startWindowed ? Window.Windowed : Window.FullScreen
    color: "#05060a"

    readonly property var s: bridge.state

    readonly property bool hasTrack: !!(s.title || s.artist || s.album || s.hasArtwork)
    readonly property bool playing: s.playbackSpeed > 0 && s.playbackState === "playing"
    readonly property bool compact: width < height * 1.08
    readonly property bool showPairing: s.pairingCode.length > 0
    readonly property bool isFullscreen: visibility === Window.FullScreen

    readonly property color primaryColor: s.palettePrimary || "#7c9cff"
    readonly property color accentColor: s.paletteAccent || "#ff7ac6"
    readonly property color onColor: s.paletteOnDark || "#f7f8ff"
    readonly property color bgColor: s.paletteBackground || "#0b0d14"

    readonly property real unitSize: Math.min(width, height) / 100
    readonly property real pad: Math.max(24, Math.min(width, height) * 0.055)
    readonly property real gap: compact
        ? Math.max(24, Math.min(width, height) * 0.04)
        : Math.max(36, Math.min(width, height) * 0.055)
    readonly property real coverSize: compact
        ? Math.min(width - 2 * pad, height * 0.44)
        : Math.min(height * 0.66, width * 0.36)
    readonly property real textWidth: compact
        ? Math.min(width - 2 * pad, coverSize * 1.35)
        : Math.min(width * 0.46, width - coverSize - gap - 2 * pad)
    readonly property real titleSize: Math.max(30, Math.min(78, textWidth * 0.105))

    property bool cursorVisible: true
    property bool hintsVisible: true
    property bool interactionVisible: false
    property string toastText: ""
    property bool toastVisible: false
    property int lastToastRev: 0
    readonly property bool showTopPills: s.connection !== "connected" || interactionVisible

    function withAlpha(c, a) {
        return Qt.rgba(c.r, c.g, c.b, a)
    }

    function fmtTime(ms) {
        var total = Math.max(0, Math.floor(ms / 1000))
        var h = Math.floor(total / 3600)
        var m = Math.floor((total % 3600) / 60)
        var sec = total % 60
        var mm = h > 0 && m < 10 ? "0" + m : "" + m
        var ss = sec < 10 ? "0" + sec : "" + sec
        return h > 0 ? h + ":" + mm + ":" + ss : mm + ":" + ss
    }

    function toggleFullscreen() {
        if (visibility === Window.FullScreen)
            visibility = Window.Windowed
        else
            visibility = Window.FullScreen
        wakeCursor()
    }

    function wakeCursor() {
        cursorVisible = true
        hintsVisible = true
        interactionVisible = true
        cursorTimer.restart()
        hintsTimer.restart()
        pillsTimer.restart()
    }

    Timer {
        id: cursorTimer
        interval: 3000
        repeat: false
        onTriggered: {
            if (root.isFullscreen) {
                root.cursorVisible = false
                root.hintsVisible = false
                root.interactionVisible = false
            }
        }
    }

    Timer {
        id: hintsTimer
        interval: 6000
        repeat: false
        onTriggered: root.hintsVisible = false
    }

    Timer {
        id: pillsTimer
        interval: 4000
        repeat: false
        onTriggered: root.interactionVisible = false
    }

    Timer {
        id: toastTimer
        interval: 3200
        repeat: false
        onTriggered: root.toastVisible = false
    }

    Connections {
        target: bridge
        function onStateChanged() {
            var st = bridge.state
            if (st.toast && st.toastRev !== root.lastToastRev) {
                root.lastToastRev = st.toastRev
                root.toastText = st.toast
                root.toastVisible = true
                toastTimer.restart()
            }
        }
    }

    Component.onCompleted: {
        cursorTimer.restart()
        hintsTimer.restart()
        rootItem.forceActiveFocus()
    }

    Item {
        id: rootItem
        anchors.fill: parent
        focus: true

        Shortcut { sequence: "F11"; onActivated: { root.wakeCursor(); root.toggleFullscreen() } }
        Shortcut { sequence: "Esc"; onActivated: { root.wakeCursor(); bridge.quit() } }
        Shortcut { sequence: "Q"; onActivated: { root.wakeCursor(); bridge.quit() } }
        Shortcut { sequence: "Ctrl+Q"; onActivated: { root.wakeCursor(); bridge.quit() } }
        Shortcut { sequence: "Space"; onActivated: { root.wakeCursor(); bridge.togglePlayPause() } }
        Shortcut { sequence: "Left"; onActivated: { root.wakeCursor(); bridge.seekRelative(-10000) } }
        Shortcut { sequence: "Right"; onActivated: { root.wakeCursor(); bridge.seekRelative(10000) } }
        Shortcut { sequence: "Up"; onActivated: { root.wakeCursor(); bridge.changeVolume(5) } }
        Shortcut { sequence: "Down"; onActivated: { root.wakeCursor(); bridge.changeVolume(-5) } }
        Shortcut { sequence: "M"; onActivated: { root.wakeCursor(); bridge.toggleMute() } }

        MouseArea {
            anchors.fill: parent
            hoverEnabled: true
            acceptedButtons: Qt.LeftButton
            cursorShape: root.cursorVisible ? Qt.ArrowCursor : Qt.BlankCursor
            onPositionChanged: root.wakeCursor()
            onPressed: root.wakeCursor()
            onDoubleClicked: root.toggleFullscreen()
        }

        // ------------------------------------------------------------------ background
        Rectangle {
            anchors.fill: parent
            color: "#05060a"
        }

        Item {
            id: backdrop
            anchors.fill: parent
            opacity: root.s.hasArtwork ? 1 : 0
            visible: opacity > 0
            Behavior on opacity {
                NumberAnimation { duration: 800; easing.type: Easing.OutCubic }
            }

            Image {
                id: backdropImage
                anchors.fill: parent
                source: root.s.backdropUrl
                fillMode: Image.PreserveAspectCrop
                asynchronous: true
                cache: false
                smooth: true
                opacity: status === Image.Ready ? 0.85 : 0
                Behavior on opacity {
                    NumberAnimation { duration: 600; easing.type: Easing.OutCubic }
                }
            }
        }

        Shape {
            anchors.fill: parent
            opacity: 0.62
            ShapePath {
                fillGradient: RadialGradient {
                    id: accentGlow
                    centerX: root.width * 0.16
                    centerY: root.height * 0.08
                    focalX: accentGlow.centerX
                    focalY: accentGlow.centerY
                    centerRadius: Math.max(root.width, root.height) * 0.72
                    GradientStop { position: 0.0; color: root.withAlpha(root.accentColor, 0.42) }
                    GradientStop { position: 1.0; color: root.withAlpha(root.accentColor, 0.0) }
                }
                startX: 0
                startY: 0
                PathLine { x: root.width; y: 0 }
                PathLine { x: root.width; y: root.height }
                PathLine { x: 0; y: root.height }
                PathLine { x: 0; y: 0 }
            }
        }

        Shape {
            anchors.fill: parent
            opacity: 0.5
            ShapePath {
                fillGradient: RadialGradient {
                    id: primaryGlow
                    centerX: root.width * 0.88
                    centerY: root.height * 0.94
                    focalX: primaryGlow.centerX
                    focalY: primaryGlow.centerY
                    centerRadius: Math.max(root.width, root.height) * 0.78
                    GradientStop { position: 0.0; color: root.withAlpha(root.primaryColor, 0.38) }
                    GradientStop { position: 1.0; color: root.withAlpha(root.primaryColor, 0.0) }
                }
                startX: 0
                startY: 0
                PathLine { x: root.width; y: 0 }
                PathLine { x: root.width; y: root.height }
                PathLine { x: 0; y: root.height }
                PathLine { x: 0; y: 0 }
            }
        }

        Rectangle {
            anchors.fill: parent
            gradient: Gradient {
                orientation: Gradient.Vertical
                GradientStop { position: 0.0; color: Qt.rgba(3 / 255, 4 / 255, 8 / 255, 0.58) }
                GradientStop { position: 0.40; color: Qt.rgba(3 / 255, 4 / 255, 8 / 255, 0.20) }
                GradientStop { position: 1.0; color: Qt.rgba(3 / 255, 4 / 255, 8 / 255, 0.86) }
            }
        }

        // ------------------------------------------------------------------ status pills
        Rectangle {
            id: statusPill
            anchors.left: parent.left
            anchors.top: parent.top
            anchors.leftMargin: root.pad
            anchors.topMargin: root.pad
            width: statusRow.width + 28
            height: 34
            radius: 17
            color: Qt.rgba(1, 1, 1, 0.07)
            border.color: Qt.rgba(1, 1, 1, 0.09)
            border.width: 1
            opacity: root.showTopPills ? 1 : 0
            visible: opacity > 0
            Behavior on opacity {
                NumberAnimation { duration: 220; easing.type: Easing.OutCubic }
            }

            Row {
                id: statusRow
                anchors.centerIn: parent
                spacing: 9

                Rectangle {
                    width: 8
                    height: 8
                    radius: 4
                    anchors.verticalCenter: parent.verticalCenter
                    color: root.s.connection === "connected"
                        ? "#5be49b"
                        : (root.s.connection === "error" ? "#ff6b6b" : root.primaryColor)

                    SequentialAnimation on opacity {
                        loops: Animation.Infinite
                        running: root.s.connection !== "connected"
                        NumberAnimation { to: 0.25; duration: 700; easing.type: Easing.InOutSine }
                        NumberAnimation { to: 1.0; duration: 700; easing.type: Easing.InOutSine }
                    }
                }

                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.s.connection === "connected"
                        ? (root.s.serverName || "Connected")
                        : (root.s.statusText || "Connecting…")
                    color: root.withAlpha(root.onColor, 0.78)
                    font.family: uiFontFamily
                    font.pixelSize: 13
                    font.weight: Font.Medium
                    font.letterSpacing: 0.3
                    elide: Text.ElideRight
                    maximumLineCount: 1
                    textFormat: Text.PlainText
                }
            }
        }

        Rectangle {
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.rightMargin: root.pad
            anchors.topMargin: root.pad
            width: volumeText.implicitWidth + 28
            height: 34
            radius: 17
            color: Qt.rgba(1, 1, 1, 0.07)
            border.color: Qt.rgba(1, 1, 1, 0.09)
            border.width: 1
            opacity: root.showTopPills ? 1 : 0
            visible: opacity > 0
            Behavior on opacity {
                NumberAnimation { duration: 220; easing.type: Easing.OutCubic }
            }

            Text {
                id: volumeText
                anchors.centerIn: parent
                text: root.s.muted ? "MUTED" : "VOL " + root.s.volume + "%"
                color: root.s.muted ? root.accentColor : root.withAlpha(root.onColor, 0.70)
                font.family: uiFontFamily
                font.pixelSize: 12
                font.weight: Font.Medium
                font.letterSpacing: 1.0
            }
        }

        // ------------------------------------------------------------------ idle view
        Item {
            id: idleView
            anchors.fill: parent
            opacity: root.hasTrack ? 0 : 1
            visible: opacity > 0
            Behavior on opacity {
                NumberAnimation { duration: 450; easing.type: Easing.OutCubic }
            }

            Column {
                anchors.centerIn: parent
                width: Math.min(root.width - 2 * root.pad, 560)
                spacing: 0

                Item {
                    width: 112
                    height: 112
                    anchors.horizontalCenter: parent.horizontalCenter

                    Rectangle {
                        id: idleDisc
                        anchors.centerIn: parent
                        width: 108
                        height: width
                        radius: width / 2
                        color: "#0c0e15"
                        border.color: root.withAlpha(root.onColor, 0.10)
                        border.width: 1

                        Repeater {
                            model: 3
                            Rectangle {
                                anchors.centerIn: parent
                                width: idleDisc.width - (index + 1) * 22
                                height: width
                                radius: width / 2
                                color: "transparent"
                                border.color: root.withAlpha(root.onColor, 0.055)
                                border.width: 1
                            }
                        }

                        Rectangle {
                            anchors.centerIn: parent
                            width: 34
                            height: width
                            radius: width / 2
                            gradient: Gradient {
                                GradientStop { position: 0.0; color: root.primaryColor }
                                GradientStop { position: 1.0; color: root.accentColor }
                            }

                            Rectangle {
                                anchors.centerIn: parent
                                width: 7
                                height: width
                                radius: width / 2
                                color: "#05060a"
                            }
                        }
                    }

                    RotationAnimator on rotation {
                        from: 0
                        to: 360
                        duration: 32000
                        loops: Animation.Infinite
                        running: !root.hasTrack && root.s.connection !== "error"
                    }
                    transformOrigin: Item.Center
                }

                Item { height: 26 }

                Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    text: "Sendspin"
                    color: root.onColor
                    font.family: uiFontFamily
                    font.pixelSize: Math.max(34, Math.min(48, root.width * 0.04))
                    font.weight: Font.DemiBold
                    font.letterSpacing: 0.8
                }

                Item { height: 10 }

                Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    text: root.s.statusText || "Waiting for music…"
                    color: root.withAlpha(root.onColor, 0.55)
                    font.family: uiFontFamily
                    font.pixelSize: 15
                    font.letterSpacing: 0.3
                    textFormat: Text.PlainText
                }
            }
        }

        // ------------------------------------------------------------------ now playing
        Item {
            id: stage
            anchors.centerIn: parent
            width: root.compact ? root.coverSize : root.coverSize + root.gap + root.textWidth
            height: root.compact
                ? root.coverSize + root.gap * 0.8 + textBlock.height
                : Math.max(root.coverSize, textBlock.height)
            opacity: root.hasTrack ? 1 : 0
            visible: opacity > 0
            Behavior on opacity {
                NumberAnimation { duration: 450; easing.type: Easing.OutCubic }
            }

            Item {
                id: coverRoot
                width: root.coverSize
                height: root.coverSize
                x: root.compact ? (stage.width - width) / 2 : 0
                y: root.compact ? 0 : (stage.height - height) / 2

                Image {
                    id: coverImage
                    anchors.centerIn: parent
                    width: root.coverSize * coverScale
                    height: width
                    source: root.s.artworkUrl
                    fillMode: Image.PreserveAspectFit
                    asynchronous: true
                    cache: false
                    smooth: true
                    visible: root.s.hasArtwork
                    opacity: status === Image.Ready ? 1 : 0
                    Behavior on opacity {
                        NumberAnimation { duration: 350; easing.type: Easing.OutCubic }
                    }
                }

                Rectangle {
                    anchors.fill: parent
                    visible: root.s.hasArtwork
                    radius: root.coverSize * 0.04
                    color: "transparent"
                    border.color: root.withAlpha(root.onColor, 0.14)
                    border.width: 1
                }

                Item {
                    id: vinyl
                    anchors.fill: parent
                    visible: !root.s.hasArtwork

                    Rectangle {
                        id: disc
                        anchors.centerIn: parent
                        width: parent.width * 0.94
                        height: width
                        radius: width / 2
                        color: "#0e1017"
                        border.color: root.withAlpha(root.onColor, 0.10)
                        border.width: 1

                        Repeater {
                            model: 6
                            Rectangle {
                                anchors.centerIn: parent
                                width: disc.width * (0.88 - index * 0.105)
                                height: width
                                radius: width / 2
                                color: "transparent"
                                border.color: root.withAlpha(root.onColor, 0.045 + (index % 2) * 0.035)
                                border.width: 1
                            }
                        }

                        Rectangle {
                            anchors.centerIn: parent
                            width: disc.width * 0.36
                            height: width
                            radius: width / 2
                            gradient: Gradient {
                                GradientStop { position: 0.0; color: root.primaryColor }
                                GradientStop { position: 1.0; color: root.accentColor }
                            }

                            Rectangle {
                                anchors.centerIn: parent
                                width: parent.width * 0.10
                                height: width
                                radius: width / 2
                                color: "#05060a"
                            }
                        }
                    }

                    RotationAnimator on rotation {
                        from: 0
                        to: 360
                        duration: 26000
                        loops: Animation.Infinite
                        running: root.playing
                    }
                    transformOrigin: Item.Center
                }
            }

            Column {
                id: textBlock
                width: root.textWidth
                x: root.compact ? (stage.width - width) / 2 : root.coverSize + root.gap
                y: root.compact
                    ? root.coverSize + root.gap * 0.8
                    : (stage.height - height) / 2
                spacing: 0

                Row {
                    id: labelRow
                    height: 16
                    spacing: 9

                    Rectangle {
                        width: 7
                        height: 7
                        radius: 4
                        anchors.verticalCenter: parent.verticalCenter
                        color: root.accentColor

                        SequentialAnimation on opacity {
                            loops: Animation.Infinite
                            running: root.playing
                            NumberAnimation { to: 0.25; duration: 650; easing.type: Easing.InOutSine }
                            NumberAnimation { to: 1.0; duration: 650; easing.type: Easing.InOutSine }
                        }
                    }

                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: "NOW PLAYING"
                        color: root.withAlpha(root.accentColor, 0.95)
                        font.family: uiFontFamily
                        font.pixelSize: Math.max(11, root.unitSize * 1.35)
                        font.weight: Font.DemiBold
                        font.letterSpacing: 2.0
                    }
                }

                Item { height: Math.max(10, root.unitSize * 1.4) }

                Text {
                    width: parent.width
                    text: root.s.title || (root.hasTrack ? "Unknown track" : "")
                    color: root.onColor
                    font.family: uiFontFamily
                    font.pixelSize: root.titleSize
                    font.weight: Font.Bold
                    font.letterSpacing: -0.6
                    lineHeight: 1.06
                    wrapMode: Text.Wrap
                    maximumLineCount: 3
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                }

                Item { height: Math.max(6, root.unitSize * 0.9) }

                Text {
                    width: parent.width
                    visible: text.length > 0
                    text: root.s.artist || (root.hasTrack ? "Unknown artist" : "")
                    color: root.withAlpha(root.onColor, 0.80)
                    font.family: uiFontFamily
                    font.pixelSize: Math.max(18, Math.min(34, root.titleSize * 0.42))
                    font.weight: Font.Medium
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                }

                Item {
                    height: Math.max(6, root.unitSize * 0.7)
                    visible: albumText.text.length > 0
                }

                Text {
                    id: albumText
                    width: parent.width
                    visible: text.length > 0
                    text: root.s.album
                    color: root.withAlpha(root.onColor, 0.52)
                    font.family: uiFontFamily
                    font.pixelSize: Math.max(13, Math.min(19, root.titleSize * 0.25))
                    font.weight: Font.Normal
                    font.letterSpacing: 0.5
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                }

                Item { height: Math.max(26, root.unitSize * 3.4) }

                Item {
                    id: progressBlock
                    width: parent.width
                    height: {
                        if (!root.s.hasProgress)
                            return 0
                        if (root.s.durationMs > 0)
                            return seekBar.height + 8 + timeRow.height
                        return liveRow.height
                    }
                    visible: root.s.hasProgress

                    SeekBar {
                        id: seekBar
                        width: parent.width
                        visible: root.s.durationMs > 0
                        durationMs: root.s.durationMs
                        positionMs: root.s.positionMs
                        anchorMs: root.s.positionAnchorMs
                        speed: root.s.playbackSpeed
                        canSeek: root.s.canSeek
                        fillStart: root.primaryColor
                        fillEnd: root.accentColor
                        onSeekRequested: function(ms) { bridge.seekTo(Math.round(ms)) }
                        onInteracted: root.wakeCursor()
                    }

                    RowLayout {
                        id: timeRow
                        visible: seekBar.visible
                        anchors.top: seekBar.bottom
                        anchors.topMargin: 6
                        width: parent.width
                        spacing: 0

                        Text {
                            text: root.fmtTime(seekBar.shownMs)
                            color: root.withAlpha(root.onColor, 0.62)
                            font.family: monoFontFamily
                            font.pixelSize: Math.max(12, root.unitSize * 1.45)
                            font.weight: Font.Medium
                        }

                        Item { Layout.fillWidth: true }

                        Text {
                            text: root.fmtTime(root.s.durationMs)
                            color: root.withAlpha(root.onColor, 0.45)
                            font.family: monoFontFamily
                            font.pixelSize: Math.max(12, root.unitSize * 1.45)
                            font.weight: Font.Medium
                        }
                    }

                    Row {
                        id: liveRow
                        visible: root.s.durationMs <= 0
                        height: 22
                        spacing: 9

                        Rectangle {
                            width: 8
                            height: 8
                            radius: 4
                            anchors.verticalCenter: parent.verticalCenter
                            color: root.accentColor

                            SequentialAnimation on opacity {
                                loops: Animation.Infinite
                                running: root.playing
                                NumberAnimation { to: 0.25; duration: 700; easing.type: Easing.InOutSine }
                                NumberAnimation { to: 1.0; duration: 700; easing.type: Easing.InOutSine }
                            }
                        }

                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: "LIVE"
                            color: root.withAlpha(root.onColor, 0.78)
                            font.family: uiFontFamily
                            font.pixelSize: Math.max(11, root.unitSize * 1.3)
                            font.weight: Font.DemiBold
                            font.letterSpacing: 2.0
                        }

                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: "STREAM"
                            color: root.withAlpha(root.onColor, 0.36)
                            font.family: uiFontFamily
                            font.pixelSize: Math.max(11, root.unitSize * 1.3)
                            font.weight: Font.DemiBold
                            font.letterSpacing: 2.0
                        }
                    }
                }
            }
        }

        // ------------------------------------------------------------------ pairing overlay
        Rectangle {
            id: pairingOverlay
            anchors.fill: parent
            visible: root.showPairing
            opacity: root.showPairing ? 1 : 0
            color: Qt.rgba(3 / 255, 4 / 255, 8 / 255, 0.80)
            Behavior on opacity {
                NumberAnimation { duration: 220 }
            }

            MouseArea {
                anchors.fill: parent
                acceptedButtons: Qt.AllButtons
                hoverEnabled: true
                cursorShape: root.cursorVisible ? Qt.ArrowCursor : Qt.BlankCursor
            }

            Rectangle {
                id: pairingCard
                anchors.centerIn: parent
                width: Math.min(root.width - 2 * root.pad, 520)
                height: pairingColumn.height + 72
                radius: 26
                color: Qt.rgba(0.055, 0.065, 0.095, 0.92)
                border.color: root.withAlpha(root.onColor, 0.12)
                border.width: 1

                Column {
                    id: pairingColumn
                    anchors.centerIn: parent
                    width: pairingCard.width - 64
                    spacing: 0

                    Text {
                        width: parent.width
                        horizontalAlignment: Text.AlignHCenter
                        text: "PAIR THIS DISPLAY"
                        color: root.accentColor
                        font.family: uiFontFamily
                        font.pixelSize: 12
                        font.weight: Font.DemiBold
                        font.letterSpacing: 2.4
                    }

                    Item { height: 16 }

                    Text {
                        width: parent.width
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.Wrap
                        text: "Enter this code on your Sendspin server"
                        color: root.withAlpha(root.onColor, 0.66)
                        font.family: uiFontFamily
                        font.pixelSize: 15
                    }

                    Item { height: 22 }

                    Text {
                        width: parent.width
                        horizontalAlignment: Text.AlignHCenter
                        text: root.s.pairingCode
                        color: root.onColor
                        font.family: monoFontFamily
                        font.pixelSize: Math.max(30, Math.min(50, root.width * 0.038))
                        font.weight: Font.DemiBold
                        font.letterSpacing: 5
                        textFormat: Text.PlainText
                    }

                    Item { height: 18 }

                    Text {
                        width: parent.width
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.Wrap
                        text: root.s.pairingError ? root.s.pairingError : "Waiting for approval…"
                        color: root.s.pairingError ? "#ff8f8f" : root.withAlpha(root.onColor, 0.45)
                        font.family: uiFontFamily
                        font.pixelSize: 13
                    }
                }
            }
        }

        // ------------------------------------------------------------------ toast
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.bottom: parent.bottom
            anchors.bottomMargin: root.pad + 26
            width: toastText.implicitWidth + 32
            height: 36
            radius: 18
            color: Qt.rgba(0.06, 0.07, 0.10, 0.92)
            border.color: root.withAlpha(root.onColor, 0.12)
            border.width: 1
            opacity: root.toastVisible ? 1 : 0
            visible: opacity > 0
            Behavior on opacity {
                NumberAnimation { duration: 200 }
            }

            Text {
                id: toastText
                anchors.centerIn: parent
                text: root.toastText
                color: root.withAlpha(root.onColor, 0.86)
                font.family: uiFontFamily
                font.pixelSize: 13
            }
        }

        // ------------------------------------------------------------------ keyboard hints
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.bottom: parent.bottom
            anchors.bottomMargin: root.pad * 0.55
            width: Math.min(root.width - 2 * root.pad, 900)
            horizontalAlignment: Text.AlignHCenter
            elide: Text.ElideRight
            text: root.width < 760
                ? "F11 · Space · ← → · ↑ ↓ · Esc"
                : "F11 Fullscreen   ·   Space Play/Pause   ·   ← → Seek   ·   ↑ ↓ Volume   ·   Esc Quit"
            color: root.withAlpha(root.onColor, 0.36)
            font.family: uiFontFamily
            font.pixelSize: 12
            font.letterSpacing: 0.4
            opacity: root.hintsVisible ? 1 : 0
            Behavior on opacity {
                NumberAnimation { duration: 500 }
            }
        }
    }
}
