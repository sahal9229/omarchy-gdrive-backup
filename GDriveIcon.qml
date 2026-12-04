import QtQuick
import QtQuick.Shapes
import qs.Commons
import qs.Commons as Commons

// Crisp vector cloud-upload / Drive badge icon that scales cleanly to bar or panel size.
Item {
  id: root

  property real iconSize: Style.font.icon
  readonly property real aspectRatio: 1.2
  property real artworkScale: 0.92
  property color color: Commons.Color.foreground

  width: iconSize * aspectRatio
  height: iconSize
  implicitWidth: iconSize * aspectRatio
  implicitHeight: iconSize

  Shape {
    anchors.fill: parent
    antialiasing: true
    layer.enabled: true
    layer.samples: 4
    scale: root.artworkScale

    // Outer cloud silhouette
    ShapePath {
      fillColor: "transparent"
      strokeColor: root.color
      strokeWidth: Math.max(1.2, root.height * 0.105)
      capStyle: ShapePath.RoundCap
      joinStyle: ShapePath.RoundJoin

      startX: root.width * 0.28
      startY: root.height * 0.78

      PathLine { x: root.width * 0.76; y: root.height * 0.78 }
      PathCubic {
        x: root.width * 0.90; y: root.height * 0.56
        control1X: root.width * 0.92; control1Y: root.height * 0.78
        control2X: root.width * 0.94; control2Y: root.height * 0.62
      }
      PathCubic {
        x: root.width * 0.72; y: root.height * 0.36
        control1X: root.width * 0.88; control1Y: root.height * 0.42
        control2X: root.width * 0.80; control2Y: root.height * 0.36
      }
      PathCubic {
        x: root.width * 0.36; y: root.height * 0.28
        control1X: root.width * 0.68; control1Y: root.height * 0.16
        control2X: root.width * 0.44; control2Y: root.height * 0.14
      }
      PathCubic {
        x: root.width * 0.16; y: root.height * 0.54
        control1X: root.width * 0.22; control1Y: root.height * 0.28
        control2X: root.width * 0.14; control2Y: root.height * 0.40
      }
      PathCubic {
        x: root.width * 0.28; y: root.height * 0.78
        control1X: root.width * 0.10; control1Y: root.height * 0.66
        control2X: root.width * 0.16; control2Y: root.height * 0.78
      }
    }

    // Upload arrow shaft
    ShapePath {
      fillColor: "transparent"
      strokeColor: root.color
      strokeWidth: Math.max(1.2, root.height * 0.105)
      capStyle: ShapePath.RoundCap
      startX: root.width * 0.50
      startY: root.height * 0.66
      PathLine { x: root.width * 0.50; y: root.height * 0.40 }
    }

    // Upload arrowhead
    ShapePath {
      fillColor: "transparent"
      strokeColor: root.color
      strokeWidth: Math.max(1.2, root.height * 0.105)
      capStyle: ShapePath.RoundCap
      joinStyle: ShapePath.RoundJoin
      startX: root.width * 0.38
      startY: root.height * 0.51
      PathLine { x: root.width * 0.50; y: root.height * 0.38 }
      PathLine { x: root.width * 0.62; y: root.height * 0.51 }
    }
  }
}
