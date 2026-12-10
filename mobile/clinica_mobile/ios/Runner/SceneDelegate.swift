import Flutter
import UIKit

class SceneDelegate: FlutterSceneDelegate {
  private var privacyCover: UIView?

  override func sceneWillResignActive(_ scene: UIScene) {
    // Install synchronously before Flutter/plugin lifecycle callbacks. A Dart
    // frame alone cannot guarantee that UIKit's background snapshot is private.
    showPrivacyCover(in: scene)
    super.sceneWillResignActive(scene)
  }

  override func sceneDidEnterBackground(_ scene: UIScene) {
    // Idempotent fallback: UIKit takes its snapshot after this callback returns.
    showPrivacyCover(in: scene)
    super.sceneDidEnterBackground(scene)
  }

  override func sceneDidBecomeActive(_ scene: UIScene) {
    super.sceneDidBecomeActive(scene)
    // The Flutter foreground barrier independently rechecks the server session.
    privacyCover?.removeFromSuperview()
    privacyCover = nil
  }

  private func showPrivacyCover(in scene: UIScene) {
    // Never select another scene's window or capture the clinical framebuffer.
    guard let sceneWindow = window
      ?? (scene as? UIWindowScene)?.windows.first(where: { $0.isKeyWindow }) else {
      return
    }
    if let cover = privacyCover, cover.superview === sceneWindow {
      cover.frame = sceneWindow.bounds
      sceneWindow.bringSubviewToFront(cover)
      return
    }
    privacyCover?.removeFromSuperview()
    let cover = UIView(frame: sceneWindow.bounds)
    cover.backgroundColor = .systemBackground
    cover.isOpaque = true
    cover.autoresizingMask = [.flexibleWidth, .flexibleHeight]
    cover.isUserInteractionEnabled = true
    cover.isAccessibilityElement = true
    cover.accessibilityLabel = "Clínica"
    cover.accessibilityViewIsModal = true

    let title = UILabel()
    title.translatesAutoresizingMaskIntoConstraints = false
    title.text = "Clínica"
    title.textColor = .label
    title.font = .systemFont(ofSize: 24, weight: .semibold)
    title.isAccessibilityElement = false
    cover.addSubview(title)
    NSLayoutConstraint.activate([
      title.centerXAnchor.constraint(equalTo: cover.centerXAnchor),
      title.centerYAnchor.constraint(equalTo: cover.centerYAnchor),
    ])
    sceneWindow.addSubview(cover)
    privacyCover = cover
  }
}
