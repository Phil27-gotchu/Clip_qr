import AppKit
import SwiftUI
import UniformTypeIdentifiers

final class FloatingWidgetPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }

    var onEscape: (() -> Void)?

    override func cancelOperation(_ sender: Any?) {
        onEscape?()
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private var statusItem: NSStatusItem!
    private var panel: FloatingWidgetPanel!
    private var hostingController: NSHostingController<ClipQRRootView>!
    private var bridge: BridgeClient!
    private var viewModel: ClipQRViewModel!
    private var clickMonitor: Any?
    private var pickingFile = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        installEditMenu()
        if offerMoveToApplicationsIfOnDiskImage() {
            return
        }
        if let ejectPath = Self.argValue("--eject-volume", in: CommandLine.arguments) {
            promptToEjectDiskImage(at: URL(fileURLWithPath: ejectPath))
        } else {
            offerEjectMountedInstallerIfPresent()
        }

        let args = CommandLine.arguments
        let pythonPath = Self.argValue("--python", in: args) ?? "/usr/bin/python3"
        let bridgeArgs: [String]
        if let bridgeArg = Self.argValue("--bridge-arg", in: args) {
            bridgeArgs = [bridgeArg]
        } else {
            let bridgePath = Self.argValue("--bridge", in: args) ?? Self.defaultBridgePath()
            bridgeArgs = ["-u", bridgePath]
        }

        bridge = BridgeClient(executablePath: pythonPath, bridgeArgs: bridgeArgs)
        try? bridge.start()

        viewModel = ClipQRViewModel(bridge: bridge)
        viewModel.onClosePanel = { [weak self] in
            self?.closePanel()
        }
        viewModel.onPickFile = { [weak self] completion in
            self?.presentOpenPanel(completion: completion)
        }
        viewModel.onSavePNG = { [weak self] image, defaultName in
            self?.presentSavePanel(image: image, defaultName: defaultName)
        }
        viewModel.onActiveShareChanged = { [weak self] active in
            self?.updateStatusIcon(active: active)
        }
        viewModel.onRouteChanged = { [weak self] in
            self?.resizePanelKeepingTop()
        }

        hostingController = NSHostingController(rootView: ClipQRRootView(vm: viewModel))

        panel = FloatingWidgetPanel(
            contentRect: NSRect(x: 0, y: 0, width: 344, height: 320),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.isFloatingPanel = true
        panel.level = .statusBar
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = true
        panel.hidesOnDeactivate = false
        panel.collectionBehavior = [.transient, .ignoresCycle, .moveToActiveSpace]
        panel.delegate = self
        panel.contentViewController = hostingController
        panel.onEscape = { [weak self] in
            self?.closePanel()
        }

        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        updateStatusIcon(active: false)
        if let button = statusItem.button {
            button.target = self
            button.action = #selector(statusItemClicked(_:))
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
        }

        if CommandLine.arguments.contains("--show-on-launch") {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
                self.openPanel()
            }
        }
    }

    private func installEditMenu() {
        let mainMenu = NSMenu()
        let editMenuItem = NSMenuItem()
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu
        mainMenu.addItem(editMenuItem)
        NSApp.mainMenu = mainMenu
    }

    func applicationWillTerminate(_ notification: Notification) {
        bridge.shutdown()
    }

    @objc private func statusItemClicked(_ sender: NSStatusBarButton) {
        if let event = NSApp.currentEvent, event.type == .rightMouseUp {
            showContextMenu()
            return
        }
        if panel.isVisible {
            closePanel()
        } else {
            openPanel()
        }
    }

    private func showContextMenu() {
        let menu = NSMenu()
        let openTitle = panel.isVisible ? "Hide ClipQR" : "Open ClipQR"
        menu.addItem(NSMenuItem(title: openTitle, action: #selector(toggleFromMenu), keyEquivalent: ""))
        menu.addItem(.separator())
        menu.addItem(NSMenuItem(title: "Quit ClipQR", action: #selector(quitApp), keyEquivalent: "q"))
        statusItem.menu = menu
        statusItem.button?.performClick(nil)
        statusItem.menu = nil
    }

    @objc private func toggleFromMenu() {
        if panel.isVisible {
            closePanel()
        } else {
            openPanel()
        }
    }

    @objc private func quitApp() {
        closePanel()
        NSApp.terminate(nil)
    }

    private func openPanel() {
        viewModel.panelDidOpen()
        positionPanel()
        NSApp.activate(ignoringOtherApps: true)
        panel.makeKeyAndOrderFront(nil)
        installOutsideClickMonitor()
    }

    private func closePanel() {
        removeOutsideClickMonitor()
        panel.orderOut(nil)
        viewModel.panelDidClose()
    }

    private func positionPanel() {
        hostingController.view.layoutSubtreeIfNeeded()
        let fitting = hostingController.view.fittingSize
        let size = NSSize(width: max(344, fitting.width), height: max(210, fitting.height))
        panel.setContentSize(size)

        guard let button = statusItem.button,
              let buttonWindow = button.window else {
            if let screen = NSScreen.main {
                let vf = screen.visibleFrame
                panel.setFrameOrigin(NSPoint(x: vf.maxX - size.width - 12, y: vf.maxY - size.height - 8))
            }
            return
        }

        let buttonRect = buttonWindow.convertToScreen(button.convert(button.bounds, to: nil))
        let screenFrame = buttonWindow.screen?.visibleFrame ?? NSScreen.main?.visibleFrame ?? .zero
        var x = buttonRect.midX - size.width / 2
        x = max(screenFrame.minX + 8, min(x, screenFrame.maxX - size.width - 8))
        let y = buttonRect.minY - size.height - 6
        panel.setFrameOrigin(NSPoint(x: x, y: y))
    }

    private func resizePanelKeepingTop() {
        guard panel.isVisible else { return }
        hostingController.view.layoutSubtreeIfNeeded()
        let fitting = hostingController.view.fittingSize
        let newSize = NSSize(width: max(344, fitting.width), height: max(210, fitting.height))
        let oldFrame = panel.frame
        let newOrigin = NSPoint(x: oldFrame.origin.x, y: oldFrame.maxY - newSize.height)
        panel.setFrame(NSRect(origin: newOrigin, size: newSize), display: true, animate: false)
    }

    private func installOutsideClickMonitor() {
        removeOutsideClickMonitor()
        clickMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
            guard let self, !self.pickingFile, self.panel.isVisible else { return }
            self.closePanel()
        }
    }

    private func removeOutsideClickMonitor() {
        if let monitor = clickMonitor {
            NSEvent.removeMonitor(monitor)
            clickMonitor = nil
        }
    }

    private func presentOpenPanel(completion: @escaping (URL?) -> Void) {
        pickingFile = true
        let openPanel = NSOpenPanel()
        openPanel.canChooseFiles = true
        openPanel.canChooseDirectories = false
        openPanel.allowsMultipleSelection = false
        openPanel.resolvesAliases = true
        NSApp.activate(ignoringOtherApps: true)
        openPanel.begin { [weak self] response in
            self?.pickingFile = false
            let url = response == .OK ? openPanel.url : nil
            completion(url)
            self?.openPanelBackAfterModal()
        }
    }

    private func openPanelBackAfterModal() {
        positionPanel()
        NSApp.activate(ignoringOtherApps: true)
        panel.makeKeyAndOrderFront(nil)
    }

    private func presentSavePanel(image: NSImage, defaultName: String) {
        pickingFile = true
        let savePanel = NSSavePanel()
        savePanel.allowedContentTypes = [.png]
        savePanel.nameFieldStringValue = defaultName
        NSApp.activate(ignoringOtherApps: true)
        savePanel.begin { [weak self] response in
            self?.pickingFile = false
            if response == .OK, let dest = savePanel.url, let data = QRRenderer.pngData(from: image) {
                try? data.write(to: dest)
            }
            self?.openPanelBackAfterModal()
        }
    }

    private func updateStatusIcon(active: Bool) {
        guard let button = statusItem?.button else { return }
        let symbolName = active ? "qrcode.viewfinder" : "qrcode"
        if let img = NSImage(systemSymbolName: symbolName, accessibilityDescription: "ClipQR") {
            img.isTemplate = true
            button.image = img
        }
        button.toolTip = active ? "ClipQR — sharing" : "ClipQR"
    }

    private static func argValue(_ flag: String, in args: [String]) -> String? {
        guard let idx = args.firstIndex(of: flag), idx + 1 < args.count else { return nil }
        return args[idx + 1]
    }

    private static func defaultBridgePath() -> String {
        let exeURL = URL(fileURLWithPath: CommandLine.arguments[0]).deletingLastPathComponent()
        let bundled = exeURL.deletingLastPathComponent().appendingPathComponent("Resources/clipqr_mac_bridge.py")
        if FileManager.default.fileExists(atPath: bundled.path) {
            return bundled.path
        }
        let cwd = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
            .appendingPathComponent("clipqr_mac_bridge.py")
        return cwd.path
    }

    private func offerMoveToApplicationsIfOnDiskImage() -> Bool {
        var url = URL(fileURLWithPath: CommandLine.arguments[0]).resolvingSymlinksInPath()
        while url.path != "/" && url.pathExtension != "app" {
            url.deleteLastPathComponent()
        }
        guard url.pathExtension == "app",
              url.path.hasPrefix("/Volumes/"),
              !FileManager.default.isWritableFile(atPath: url.deletingLastPathComponent().path),
              let appsDir = FileManager.default.urls(for: .applicationDirectory, in: .localDomainMask).first else {
            return false
        }

        let destURL = appsDir.appendingPathComponent(url.lastPathComponent)
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = "Move ClipQR to Applications?"
        alert.informativeText = "ClipQR is running from the disk image. Move it to your Applications folder so it stays installed after you eject the disk image."
        alert.alertStyle = .informational
        alert.addButton(withTitle: "Move to Applications")
        alert.addButton(withTitle: "Not Now")

        guard alert.runModal() == .alertFirstButtonReturn else {
            return false
        }

        do {
            let fm = FileManager.default
            let sourceVolume = url.deletingLastPathComponent()
            if fm.fileExists(atPath: destURL.path) {
                try fm.trashItem(at: destURL, resultingItemURL: nil)
            }
            try fm.copyItem(at: url, to: destURL)
            let config = NSWorkspace.OpenConfiguration()
            config.arguments = ["--eject-volume", sourceVolume.path]
            NSWorkspace.shared.openApplication(at: destURL, configuration: config) { _, _ in
                DispatchQueue.main.async {
                    NSApp.terminate(nil)
                }
            }
            return true
        } catch {
            let errAlert = NSAlert(error: error)
            errAlert.runModal()
            return false
        }
    }

    private func offerEjectMountedInstallerIfPresent() {
        var appURL = URL(fileURLWithPath: CommandLine.arguments[0]).resolvingSymlinksInPath()
        while appURL.path != "/" && appURL.pathExtension != "app" {
            appURL.deleteLastPathComponent()
        }
        guard appURL.pathExtension == "app",
              !appURL.path.hasPrefix("/Volumes/") else {
            return
        }

        let fm = FileManager.default
        let volumesURL = URL(fileURLWithPath: "/Volumes", isDirectory: true)
        guard let volumes = try? fm.contentsOfDirectory(
            at: volumesURL,
            includingPropertiesForKeys: nil,
            options: [.skipsHiddenFiles]
        ) else { return }

        let dismissed = Set(UserDefaults.standard.stringArray(forKey: "dismissedEjectVolumes") ?? [])
        for vol in volumes where vol.lastPathComponent.hasPrefix("ClipQR") {
            if dismissed.contains(vol.path) { continue }
            let dmgApp = vol.appendingPathComponent("ClipQR.app")
            let dmgAppsLink = vol.appendingPathComponent("Applications")
            if fm.fileExists(atPath: dmgApp.path) && fm.fileExists(atPath: dmgAppsLink.path) {
                promptToEjectDiskImage(at: vol)
                break
            }
        }
    }

    private func promptToEjectDiskImage(at volumeURL: URL) {
        guard FileManager.default.fileExists(atPath: volumeURL.path) else { return }
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = "Eject ClipQR Disk Image?"
        alert.informativeText = "ClipQR is installed in Applications. Would you like to eject \"\(volumeURL.lastPathComponent)\"?"
        alert.alertStyle = .informational
        alert.addButton(withTitle: "Eject Disk Image")
        alert.addButton(withTitle: "Keep Mounted")

        if alert.runModal() == .alertFirstButtonReturn {
            do {
                try NSWorkspace.shared.unmountAndEjectDevice(at: volumeURL)
            } catch {
                let errAlert = NSAlert(error: error)
                errAlert.runModal()
            }
        } else {
            var dismissed = UserDefaults.standard.stringArray(forKey: "dismissedEjectVolumes") ?? []
            if !dismissed.contains(volumeURL.path) {
                dismissed.append(volumeURL.path)
                UserDefaults.standard.set(dismissed, forKey: "dismissedEjectVolumes")
            }
        }
    }
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    let delegate = AppDelegate()
    app.delegate = delegate
    app.run()
}
