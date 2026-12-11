import Flutter
import UIKit
import UniformTypeIdentifiers
import PDFKit
import AVKit
import ImageIO

/// Local bytes only. The server URL and credentials never reach this bridge.
final class ClinicalFilesPlugin: NSObject, FlutterPlugin, UIDocumentPickerDelegate, UIAdaptivePresentationControllerDelegate {
  private let registrar: FlutterPluginRegistrar
  private var pending: FlutterResult?
  private var action = ""
  private var epoch = 0
  private var maxBytes = 32 * 1024 * 1024
  private var allowed = Set<String>()
  private var presented: UIViewController?
  private var temporary: URL?
  private var exports = Set<URL>()
  private let worker = DispatchQueue(label: "clinica.files.private", qos: .userInitiated)
  private static let mimes = [
    "pdf": "application/pdf", "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "webp": "image/webp", "mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm",
    "avi": "video/x-msvideo", "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  ]

  private init(registrar: FlutterPluginRegistrar) { self.registrar = registrar; super.init(); purge() }
  static func register(with registrar: FlutterPluginRegistrar) {
    let plugin = ClinicalFilesPlugin(registrar: registrar)
    let channel = FlutterMethodChannel(name: "clinica/native_files", binaryMessenger: registrar.messenger())
    registrar.addMethodCallDelegate(plugin, channel: channel)
  }

  func handle(_ call: FlutterMethodCall, result: @escaping FlutterResult) {
    if call.method == "clear" {
      let preserve = (call.arguments as? [String: Any])?["preserveExports"] as? Bool == true
      epoch += 1
      presented?.dismiss(animated: false)
      finish(error: "cancelled")
      if !preserve {
        for url in exports { removeOwned(url) }
        exports.removeAll()
      }
      purge()
      result(nil)
      return
    }
    guard ["pick", "view", "share"].contains(call.method) else { result(FlutterMethodNotImplemented); return }
    guard pending == nil else { result(FlutterError(code: "busy", message: nil, details: nil)); return }
    guard call.method != "share" || exports.count < 2 else { result(FlutterError(code: "busy", message: nil, details: nil)); return }
    guard let args = call.arguments as? [String: Any], let presenter = presenter() else {
      result(FlutterError(code: "unavailable", message: nil, details: nil)); return
    }
    pending = result
    action = call.method
    epoch += 1
    let ticket = epoch
    if call.method == "pick" {
      guard let exts = args["extensions"] as? [String], !exts.isEmpty,
            exts.allSatisfy({ Self.mimes[$0] != nil }), let cap = args["maxBytes"] as? Int,
            cap > 0, cap <= 32 * 1024 * 1024 else { finish(error: "unsupported"); return }
      allowed = Set(exts); maxBytes = cap
      let types = exts.compactMap { UTType(filenameExtension: $0) }
      guard !types.isEmpty else { finish(error: "unsupported"); return }
      // Open a user-chosen document read-only; never export or edit the original.
      let picker = UIDocumentPickerViewController(forOpeningContentTypes: types, asCopy: false)
      picker.delegate = self
      picker.allowsMultipleSelection = false
      presented = picker
      presenter.present(picker, animated: true)
      picker.presentationController?.delegate = self
      return
    }
    guard let name = args["name"] as? String, validName(name),
          let data = args["bytes"] as? FlutterStandardTypedData, !data.data.isEmpty,
          let mime = args["mime"] as? String, Self.mimes[(name as NSString).pathExtension.lowercased()] == mime else {
      finish(error: "unsupported"); return
    }
    guard data.data.count <= 32 * 1024 * 1024 else { finish(error: "too_large"); return }
    let ext = (name as NSString).pathExtension.lowercased()
    if call.method == "view" && ["doc", "docx"].contains(ext) { finish(error: "unsupported"); return }
    let method = call.method
    worker.async { [weak self] in
      guard let self = self else { return }
      var owned: URL?
      do {
        let directory = self.directory()
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
          attributes: [.protectionKey: FileProtectionType.complete])
        var file = directory.appendingPathComponent("\(UUID().uuidString.lowercased()).\(ext)")
        owned = file
        try data.data.write(to: file, options: [.atomic, .completeFileProtection])
        var policy = URLResourceValues(); policy.isExcludedFromBackup = true
        try file.setResourceValues(policy)
        DispatchQueue.main.async {
          guard ticket == self.epoch, self.pending != nil else { self.removeOwned(file); return }
          self.temporary = file
          if method == "share" {
            let share = UIActivityViewController(activityItems: [file], applicationActivities: nil)
            // No recipient or transport is preselected, and no implicit send.
            share.completionWithItemsHandler = { [weak self] _, _, _, _ in
              guard let self = self, ticket == self.epoch else { return }; self.finish()
            }
            if let pop = share.popoverPresentationController {
              pop.sourceView = presenter.view
              pop.sourceRect = CGRect(x: presenter.view.bounds.midX, y: presenter.view.bounds.midY, width: 1, height: 1)
            }
            self.presented = share
            presenter.present(share, animated: true)
            share.presentationController?.delegate = self
          } else {
            let preview = ClinicalPrivatePreview(file: file, mime: mime)
            preview.completed = { [weak self] in
              guard let self = self, ticket == self.epoch else { return }; self.finish()
            }
            let nav = UINavigationController(rootViewController: preview)
            self.presented = nav
            presenter.present(nav, animated: true)
            nav.presentationController?.delegate = self
          }
        }
      } catch {
        if let file = owned { self.removeOwned(file) }
        DispatchQueue.main.async { if ticket == self.epoch { self.finish(error: "unavailable") } }
      }
    }
  }

  func documentPickerWasCancelled(_ controller: UIDocumentPickerViewController) {
    if controller === presented { finish() }
  }
  func documentPicker(_ controller: UIDocumentPickerViewController, didPickDocumentsAt urls: [URL]) {
    guard controller === presented else { return }
    guard urls.count == 1, let url = urls.first, validName(url.lastPathComponent),
          allowed.contains(url.pathExtension.lowercased()) else { finish(error: "unsupported"); return }
    let ticket = epoch, cap = maxBytes
    worker.async { [weak self] in
      guard let self = self else { return }
      let scoped = url.startAccessingSecurityScopedResource()
      defer { if scoped { url.stopAccessingSecurityScopedResource() } }
      var coordinationError: NSError?
      var selected: Data?
      var failure: String?
      NSFileCoordinator(filePresenter: nil).coordinate(readingItemAt: url, options: .withoutChanges, error: &coordinationError) { coordinated in
        do {
          let attrs = try FileManager.default.attributesOfItem(atPath: coordinated.path)
          if let size = attrs[.size] as? NSNumber, size.int64Value > Int64(cap) { failure = "too_large"; return }
          let handle = try FileHandle(forReadingFrom: coordinated)
          defer { try? handle.close() }
          var data = Data()
          while let chunk = try handle.read(upToCount: 65536), !chunk.isEmpty {
            if data.count + chunk.count > cap { failure = "too_large"; return }
            data.append(chunk)
          }
          if data.isEmpty { failure = "unavailable" } else { selected = data }
        } catch { failure = "unavailable" }
      }
      DispatchQueue.main.async {
        guard ticket == self.epoch, self.pending != nil else { return }
        if coordinationError != nil { self.finish(error: "unavailable"); return }
        guard let data = selected, failure == nil else { self.finish(error: failure ?? "unavailable"); return }
        self.finish(value: ["name": url.lastPathComponent,
          "mime": Self.mimes[url.pathExtension.lowercased()] ?? "application/octet-stream",
          "bytes": FlutterStandardTypedData(bytes: data)])
      }
    }
  }
  func presentationControllerDidDismiss(_ presentationController: UIPresentationController) {
    if presentationController.presentedViewController === presented { finish() }
  }
  private func presenter() -> UIViewController? {
    var current = registrar.viewController()
    while let next = current?.presentedViewController, !next.isBeingDismissed { current = next }
    return current
  }
  private func validName(_ name: String) -> Bool {
    !name.isEmpty && name.count <= 255 && !name.contains("/") && !name.contains("\\") &&
      name.unicodeScalars.allSatisfy({ $0.value >= 32 && $0.value != 127 }) &&
      Self.mimes[(name as NSString).pathExtension.lowercased()] != nil
  }
  private func directory() -> URL {
    FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
      .appendingPathComponent("clinical_transient", isDirectory: true)
  }
  private func removeOwned(_ file: URL) {
    let root = directory().resolvingSymlinksInPath().standardizedFileURL
    let safe = file.resolvingSymlinksInPath().standardizedFileURL
    let name = safe.lastPathComponent
    let id = (name as NSString).deletingPathExtension
    guard safe.deletingLastPathComponent() == root, UUID(uuidString: id) != nil,
          Self.mimes[safe.pathExtension] != nil else { return }
    try? FileManager.default.removeItem(at: safe)
  }
  private func purge() {
    guard let files = try? FileManager.default.contentsOfDirectory(at: directory(), includingPropertiesForKeys: [.isRegularFileKey]) else { return }
    for file in files {
      if !exports.contains(file) && (try? file.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile) == true { removeOwned(file) }
    }
  }
  private func finish(value: Any? = nil, error: String? = nil) {
    let callback = pending
    pending = nil
    presented = nil
    if let file = temporary {
      if action == "share" && error == nil {
        // An OS completion callback is not confirmation of patient delivery.
        exports.insert(file)
        DispatchQueue.main.asyncAfter(deadline: .now() + 120) { [weak self] in
          guard let self = self else { return }
          self.removeOwned(file); self.exports.remove(file)
        }
      } else { removeOwned(file) }
    }
    temporary = nil
    action = ""
    if let error = error { callback?(FlutterError(code: error, message: nil, details: nil)) }
    else { callback?(value) }
  }
}

/// PDFKit/image/video presentation without a browser, editing or hidden export.
private final class ClinicalPrivatePreview: UIViewController {
  private let file: URL
  private let mime: String
  private var player: AVPlayer?
  private var backgroundObserver: NSObjectProtocol?
  var completed: (() -> Void)?
  init(file: URL, mime: String) { self.file = file; self.mime = mime; super.init(nibName: nil, bundle: nil) }
  required init?(coder: NSCoder) { fatalError("Not a storyboard destination") }
  override func viewDidLoad() {
    super.viewDidLoad()
    title = "Documento clínico"
    view.backgroundColor = UIColor(red: 0.95, green: 0.97, blue: 0.98, alpha: 1)
    navigationItem.leftBarButtonItem = UIBarButtonItem(title: "Cerrar", style: .done, target: self, action: #selector(closePreview))
    var content: UIView
    if mime == "application/pdf", let document = PDFDocument(url: file) {
      let pdf = PDFView(); pdf.document = document; pdf.autoScales = true
      content = pdf
    } else if mime.hasPrefix("image/"), let source = CGImageSourceCreateWithURL(file as CFURL, nil),
              let image = CGImageSourceCreateThumbnailAtIndex(source, 0, [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceThumbnailMaxPixelSize: 2048,
                kCGImageSourceCreateThumbnailWithTransform: true,
              ] as CFDictionary) {
      let display = UIImageView(image: UIImage(cgImage: image)); display.contentMode = .scaleAspectFit
      content = display
    } else if mime.hasPrefix("video/") {
      let controller = AVPlayerViewController()
      controller.allowsPictureInPicturePlayback = false
      player = AVPlayer(url: file); controller.player = player
      addChild(controller); content = controller.view; controller.didMove(toParent: self)
    } else {
      let label = UILabel(); label.text = "No se pudo mostrar este archivo. El original se conserva."
      label.numberOfLines = 0; label.textAlignment = .center; content = label
    }
    content.translatesAutoresizingMaskIntoConstraints = false
    view.addSubview(content)
    NSLayoutConstraint.activate([
      content.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor),
      content.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor),
      content.leadingAnchor.constraint(equalTo: view.leadingAnchor), content.trailingAnchor.constraint(equalTo: view.trailingAnchor),
    ])
    backgroundObserver = NotificationCenter.default.addObserver(forName: UIApplication.willResignActiveNotification,
      object: nil, queue: .main) { [weak self] _ in self?.player?.pause() }
  }
  @objc private func closePreview() {
    player?.pause()
    let callback = completed
    completed = nil
    dismiss(animated: true, completion: callback)
  }
  deinit { if let observer = backgroundObserver { NotificationCenter.default.removeObserver(observer) } }
}
