import AppKit
import Combine
import CoreLocation
import CoreWLAN
import Foundation
import SwiftUI

enum PanelRoute: Equatable {
    case home
    case link
    case fileChoice(URL)
    case uploading(URL)
    case wifi
    case result(QRResult)
}

@MainActor
final class WifiLocationHelper: NSObject, CLLocationManagerDelegate {
    let manager = CLLocationManager()
    var onAuthorized: (() -> Void)?

    override init() {
        super.init()
        manager.delegate = self
    }

    nonisolated func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        let status = manager.authorizationStatus
        if status == .authorizedAlways || status == .authorized {
            Task { @MainActor in
                self.onAuthorized?()
            }
        }
    }
}

@MainActor
final class ClipQRViewModel: ObservableObject {
    @Published var route: PanelRoute = .home
    @Published var clipboardSubtitle: String = "Nothing copied yet."
    @Published var clipboardAvailable: Bool = false
    @Published var linkInput: String = ""
    @Published var linkError: String?
    @Published var wifiSSID: String = ""
    @Published var wifiSecurity: String = "WPA"
    @Published var wifiNeedsPassword: Bool = true
    @Published var wifiPassword: String = ""
    @Published var wifiLoading: Bool = false
    @Published var wifiEditingSSID: Bool = false
    @Published var wifiRememberPassword: Bool = false
    @Published var wifiShowPassword: Bool = false
    @Published var wifiError: String?
    @Published var uploadStatus: String = "Preparing upload..."
    @Published var uploadFraction: Double?
    @Published var uploadError: String?
    @Published var homeError: String?
    @Published var activeShare: Bool = false
    @Published var copiedFeedback: Bool = false
    @Published var hoveredRow: String? = nil

    private let bridge: BridgeClient
    private let wifiLocation = WifiLocationHelper()
    var onClosePanel: (() -> Void)?
    var onPickFile: ((@escaping (URL?) -> Void) -> Void)?
    var onSavePNG: ((NSImage, String) -> Void)?
    var onActiveShareChanged: ((Bool) -> Void)?
    var onRouteChanged: (() -> Void)?

    init(bridge: BridgeClient) {
        self.bridge = bridge
        self.bridge.onUploadEvent = { [weak self] event, payload in
            Task { @MainActor in
                self?.handleUploadEvent(event, payload: payload)
            }
        }
        self.wifiLocation.onAuthorized = { [weak self] in
            guard let self, case .wifi = self.route else { return }
            if let native = self.detectNativeWifi() {
                self.wifiError = nil
                self.applyDetectedWifi(ssid: native.ssid, security: native.security)
            }
        }
    }

    func panelDidOpen() {
        homeError = nil
        copiedFeedback = false
        bridge.send(op: "open_clipboard") { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let dict):
                if let qr = BridgeClient.parseQRResult(dict) {
                    self.setActiveShare(qr.activeShare)
                    self.route = .result(qr)
                } else {
                    self.route = .home
                }
            case .failure:
                self.route = .home
            }
            self.refreshClipboardStatus()
        }
    }

    func panelDidClose() {
        bridge.send(op: "cancel_upload") { _ in }
        bridge.send(op: "stop_share") { [weak self] _ in
            self?.setActiveShare(false)
        }
    }

    func refreshClipboardStatus() {
        bridge.send(op: "clipboard_status") { [weak self] result in
            guard let self else { return }
            if case .success(let dict) = result {
                self.clipboardAvailable = (dict["available"] as? Bool) ?? false
                self.clipboardSubtitle = (dict["subtitle"] as? String) ?? "Nothing copied yet."
            }
        }
    }

    func openClipboardRow() {
        homeError = nil
        bridge.send(op: "open_clipboard") { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let dict):
                if let qr = BridgeClient.parseQRResult(dict) {
                    self.setActiveShare(qr.activeShare)
                    self.route = .result(qr)
                }
            case .failure(let err):
                self.homeError = err.localizedDescription
                self.refreshClipboardStatus()
            }
        }
    }

    func openLocalFilePicker() {
        homeError = nil
        onPickFile? { [weak self] url in
            guard let self, let url else { return }
            self.route = .fileChoice(url)
        }
    }

    func shareLocalNetwork(url: URL) {
        homeError = nil
        bridge.send(op: "share_file_local", params: ["path": url.path]) { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let dict):
                if let qr = BridgeClient.parseQRResult(dict) {
                    self.setActiveShare(qr.activeShare)
                    self.route = .result(qr)
                }
            case .failure(let err):
                self.homeError = err.localizedDescription
                self.route = .home
            }
        }
    }

    func shareInternet(url: URL) {
        uploadError = nil
        uploadFraction = nil
        uploadStatus = "Starting upload..."
        route = .uploading(url)
        bridge.send(op: "start_upload_online", params: ["path": url.path]) { [weak self] result in
            if case .failure(let err) = result {
                self?.uploadError = err.localizedDescription
            }
        }
    }

    func cancelUpload() {
        bridge.send(op: "cancel_upload") { _ in }
        route = .home
    }

    func switchLANInterface(ip: String, current: QRResult) {
        bridge.send(op: "switch_lan_ip", params: ["ip": ip]) { [weak self] result in
            guard let self else { return }
            if case .success(let dict) = result,
               let payload = dict["payload"] as? String,
               let matrix = dict["matrix"] as? [[Bool]] {
                let updated = QRResult(
                    kind: current.kind,
                    payload: payload,
                    caption: current.caption,
                    matrix: matrix,
                    activeShare: current.activeShare,
                    selectedIP: ip,
                    interfaces: current.interfaces
                )
                self.route = .result(updated)
            }
        }
    }

    func stopSharing() {
        bridge.send(op: "stop_share") { [weak self] _ in
            self?.setActiveShare(false)
            self?.route = .home
            self?.refreshClipboardStatus()
        }
    }

    func openWebLink() {
        linkError = nil
        if let clip = NSPasteboard.general.string(forType: .string)?
            .trimmingCharacters(in: .whitespacesAndNewlines),
           clip.lowercased().hasPrefix("http://") || clip.lowercased().hasPrefix("https://") {
            linkInput = clip
        } else {
            linkInput = ""
        }
        route = .link
    }

    func createWebLinkQR() {
        linkError = nil
        let trimmed = linkInput.trimmingCharacters(in: .whitespacesAndNewlines)
        bridge.send(op: "qr_for_link", params: ["url": trimmed]) { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let dict):
                if let qr = BridgeClient.parseQRResult(dict) {
                    self.setActiveShare(false)
                    self.route = .result(qr)
                }
            case .failure(let err):
                self.linkError = err.localizedDescription
            }
        }
    }

    func openWifi() {
        wifiError = nil
        wifiLoading = true
        wifiPassword = ""
        wifiEditingSSID = false
        wifiShowPassword = false
        route = .wifi

        if let native = detectNativeWifi() {
            applyDetectedWifi(ssid: native.ssid, security: native.security)
            wifiLoading = false
            return
        }

        if wifiLocation.manager.authorizationStatus == .notDetermined {
            wifiLocation.manager.requestWhenInUseAuthorization()
        }

        bridge.send(op: "detect_wifi") { [weak self] result in
            guard let self else { return }
            self.wifiLoading = false
            if let native = self.detectNativeWifi() {
                self.applyDetectedWifi(ssid: native.ssid, security: native.security)
                return
            }
            switch result {
            case .success(let dict):
                let ssid = (dict["ssid"] as? String) ?? ""
                let security = (dict["security"] as? String) ?? "WPA"
                self.applyDetectedWifi(ssid: ssid, security: security)
            case .failure(let err):
                self.wifiSSID = ""
                self.wifiEditingSSID = true
                self.wifiRememberPassword = false
                self.wifiError = err.localizedDescription
            }
        }
    }

    private func applyDetectedWifi(ssid: String, security: String) {
        self.wifiSSID = ssid
        self.wifiSecurity = security
        self.wifiNeedsPassword = security != "nopass"
        let saved = self.savedWifiPassword(for: ssid)
        if let saved, !saved.isEmpty {
            self.wifiPassword = saved
            self.wifiRememberPassword = true
        } else {
            self.wifiPassword = ""
            self.wifiRememberPassword = false
        }
        self.wifiEditingSSID = ssid.isEmpty
        if !self.wifiNeedsPassword && !ssid.isEmpty {
            self.createWifiQR()
        }
    }

    private func detectNativeWifi() -> (ssid: String, security: String)? {
        guard let iface = CWWiFiClient.shared().interface(),
              let rawSSID = iface.ssid()?.trimmingCharacters(in: .whitespacesAndNewlines),
              !rawSSID.isEmpty,
              rawSSID != "<redacted>" else {
            return nil
        }
        let sec: String
        switch iface.security() {
        case .none:
            sec = "nopass"
        case .WEP:
            sec = "WEP"
        default:
            sec = "WPA"
        }
        return (rawSSID, sec)
    }

    func createWifiQR() {
        wifiError = nil
        let ssid = wifiSSID.trimmingCharacters(in: .whitespacesAndNewlines)
        saveWifiPassword(wifiRememberPassword ? wifiPassword : nil, for: ssid)
        bridge.send(
            op: "qr_for_wifi",
            params: [
                "ssid": ssid,
                "security": wifiSecurity,
                "password": wifiPassword
            ]
        ) { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let dict):
                if let qr = BridgeClient.parseQRResult(dict) {
                    self.setActiveShare(false)
                    self.route = .result(qr)
                }
            case .failure(let err):
                self.wifiError = err.localizedDescription
            }
        }
    }

    private func savedWifiPassword(for ssid: String) -> String? {
        guard !ssid.isEmpty else { return nil }
        let dict = UserDefaults.standard.dictionary(forKey: "savedWifiPasswords") as? [String: String]
        return dict?[ssid]
    }

    private func saveWifiPassword(_ password: String?, for ssid: String) {
        guard !ssid.isEmpty else { return }
        var dict = (UserDefaults.standard.dictionary(forKey: "savedWifiPasswords") as? [String: String]) ?? [:]
        if let password, !password.isEmpty {
            dict[ssid] = password
        } else {
            dict.removeValue(forKey: ssid)
        }
        UserDefaults.standard.set(dict, forKey: "savedWifiPasswords")
    }

    func copyQRImage(_ qr: QRResult) {
        guard let image = QRRenderer.image(from: qr.matrix) else { return }
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.writeObjects([image])
        copiedFeedback = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { [weak self] in
            self?.copiedFeedback = false
        }
    }

    func saveQRPNG(_ qr: QRResult) {
        guard let image = QRRenderer.image(from: qr.matrix) else { return }
        onSavePNG?(image, "clipqr.png")
    }

    func goHome() {
        if case .result(let qr) = route, qr.activeShare {
            bridge.send(op: "stop_share") { [weak self] _ in
                self?.setActiveShare(false)
            }
        }
        if case .uploading = route {
            bridge.send(op: "cancel_upload") { _ in }
        }
        route = .home
        refreshClipboardStatus()
    }

    private func setActiveShare(_ active: Bool) {
        activeShare = active
        onActiveShareChanged?(active)
    }

    private func handleUploadEvent(_ event: String, payload: [String: Any]) {
        switch event {
        case "upload_status":
            uploadStatus = (payload["message"] as? String) ?? "Uploading..."
        case "upload_progress":
            let sent = (payload["sent"] as? Double) ?? 0
            let total = (payload["total"] as? Double) ?? 0
            if total > 0 {
                uploadFraction = min(1.0, max(0.0, sent / total))
            }
        case "upload_done":
            if let resultDict = payload["result"] as? [String: Any],
               let qr = BridgeClient.parseQRResult(resultDict) {
                setActiveShare(false)
                route = .result(qr)
            }
        case "upload_error":
            uploadError = (payload["error"] as? String) ?? "Upload failed."
        default:
            break
        }
    }
}

struct ClipQRRootView: View {
    @ObservedObject var vm: ClipQRViewModel
    @Environment(\.colorScheme) private var colorScheme

    var body: some View {
        Group {
            #if compiler(>=6.2)
            if #available(macOS 26.0, *) {
                GlassEffectContainer(spacing: 10) {
                    panelContent
                        .glassEffect(.regular, in: RoundedRectangle(cornerRadius: 22, style: .continuous))
                        .overlay(specularRim)
                }
            } else {
                fallbackPanel
            }
            #else
            fallbackPanel
            #endif
        }
        .frame(width: 332)
        .padding(6)
        .animation(.snappy(duration: 0.22), value: vm.route)
        .onChange(of: vm.route) {
            DispatchQueue.main.async {
                vm.onRouteChanged?()
            }
        }
    }

    private var fallbackPanel: some View {
        panelContent
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 22, style: .continuous))
            .overlay(specularRim)
    }

    private var specularRim: some View {
        RoundedRectangle(cornerRadius: 22, style: .continuous)
            .strokeBorder(
                LinearGradient(
                    colors: [
                        Color.white.opacity(colorScheme == .dark ? 0.26 : 0.75),
                        Color.white.opacity(colorScheme == .dark ? 0.08 : 0.22),
                        Color.black.opacity(colorScheme == .dark ? 0.20 : 0.06),
                    ],
                    startPoint: .topLeading,
                    endPoint: .bottomTrailing
                ),
                lineWidth: 1
            )
    }

    private var cardFill: Color {
        colorScheme == .dark
            ? Color.white.opacity(0.075)
            : Color.white.opacity(0.62)
    }

    private var cardBorder: Color {
        colorScheme == .dark
            ? Color.white.opacity(0.12)
            : Color.black.opacity(0.07)
    }

    private var panelContent: some View {
        VStack(alignment: .leading, spacing: 14) {
            headerBar
            Group {
                switch vm.route {
                case .home:
                    homeView
                case .link:
                    linkView
                case .fileChoice(let url):
                    fileChoiceView(url: url)
                case .uploading(let url):
                    uploadingView(url: url)
                case .wifi:
                    wifiView
                case .result(let qr):
                    resultView(qr: qr)
                }
            }
            .transition(.opacity.combined(with: .scale(scale: 0.985)))
        }
        .padding(16)
    }

    private var isHome: Bool {
        if case .home = vm.route { return true }
        return false
    }

    private var headerBar: some View {
        HStack(spacing: 10) {
            if isHome {
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(Color.accentColor.gradient)
                    .frame(width: 28, height: 28)
                    .overlay(
                        Image(systemName: "qrcode")
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(.white)
                    )
            } else {
                circleHeaderButton(systemName: "chevron.left") {
                    vm.goHome()
                }
                .help("Back")
            }

            Text("ClipQR")
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(.primary)

            Spacer()

            circleHeaderButton(systemName: "xmark") {
                vm.onClosePanel?()
            }
            .help("Close")
        }
    }

    @ViewBuilder
    private func circleHeaderButton(systemName: String, action: @escaping () -> Void) -> some View {
        #if compiler(>=6.2)
        if #available(macOS 26.0, *) {
            Button(action: action) {
                Image(systemName: systemName)
                    .font(.system(size: 12, weight: .semibold))
                    .frame(width: 28, height: 28)
            }
            .buttonStyle(.glass)
            .clipShape(Circle())
        } else {
            fallbackCircleButton(systemName: systemName, action: action)
        }
        #else
        fallbackCircleButton(systemName: systemName, action: action)
        #endif
    }

    private func fallbackCircleButton(systemName: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: systemName)
                .font(.system(size: 12, weight: .semibold))
                .frame(width: 28, height: 28)
                .background(Color.primary.opacity(0.08), in: Circle())
        }
        .buttonStyle(.plain)
    }

    private var homeView: some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Choose what to share")
                    .font(.system(size: 21, weight: .bold))
                    .foregroundStyle(.primary)
                Text("Create a QR code for another device.")
                    .font(.system(size: 13))
                    .foregroundStyle(.secondary)
            }

            if let err = vm.homeError {
                errorBanner(err)
            }

            VStack(spacing: 0) {
                chooserRow(
                    icon: "doc.on.clipboard",
                    title: "Clipboard",
                    subtitle: vm.clipboardSubtitle
                ) {
                    vm.openClipboardRow()
                }
                rowDivider
                chooserRow(icon: "folder", title: "Local file", subtitle: nil) {
                    vm.openLocalFilePicker()
                }
                rowDivider
                chooserRow(icon: "link", title: "Web link", subtitle: nil) {
                    vm.openWebLink()
                }
                rowDivider
                chooserRow(icon: "wifi", title: "Wi-Fi network", subtitle: nil) {
                    vm.openWifi()
                }
            }
            .background(cardFill, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .strokeBorder(cardBorder, lineWidth: 1)
            )
            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
        }
    }

    private var rowDivider: some View {
        Rectangle()
            .fill(cardBorder)
            .frame(height: 1)
            .padding(.leading, 42)
            .padding(.trailing, 12)
    }

    private func chooserRow(
        icon: String,
        title: String,
        subtitle: String?,
        action: @escaping () -> Void
    ) -> some View {
        let isHovered = vm.hoveredRow == title
        return Button(action: action) {
            HStack(spacing: 10) {
                Image(systemName: icon)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(isHovered ? Color.accentColor : Color.secondary)
                    .frame(width: 20)

                VStack(alignment: .leading, spacing: 1.5) {
                    Text(title)
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(.primary)
                    if let subtitle {
                        Text(subtitle)
                            .font(.system(size: 11.5))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                            .truncationMode(.tail)
                    }
                }
                Spacer()
                Image(systemName: "chevron.right")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(isHovered ? .secondary : .tertiary)
                    .offset(x: isHovered ? 1.5 : 0)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 10)
            .background(
                isHovered
                    ? (colorScheme == .dark ? Color.white.opacity(0.09) : Color.black.opacity(0.05))
                    : Color.clear
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering in
            withAnimation(.easeOut(duration: 0.14)) {
                vm.hoveredRow = hovering ? title : (vm.hoveredRow == title ? nil : vm.hoveredRow)
            }
        }
    }

    private var linkView: some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Share a link")
                    .font(.system(size: 21, weight: .bold))
                    .foregroundStyle(.primary)
                Text("Enter a web address to turn it into a QR code.")
                    .font(.system(size: 13))
                    .foregroundStyle(.secondary)
            }

            VStack(alignment: .leading, spacing: 6) {
                Text("Web address")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(.secondary)

                TextField("https://example.com", text: $vm.linkInput)
                    .textFieldStyle(.plain)
                    .font(.system(size: 14))
                    .padding(.horizontal, 12)
                    .padding(.vertical, 9)
                    .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .strokeBorder(Color.accentColor.opacity(0.75), lineWidth: 1.5)
                    )
                    .onSubmit {
                        vm.createWebLinkQR()
                    }

                if let err = vm.linkError {
                    Text(err)
                        .font(.system(size: 12))
                        .foregroundStyle(.red)
                } else {
                    Text("Use an http:// or https:// address.")
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                }
            }

            HStack(spacing: 10) {
                secondaryPillButton("Cancel") {
                    vm.goHome()
                }
                primaryPillButton("Create QR code") {
                    vm.createWebLinkQR()
                }
            }
        }
    }

    private func fileChoiceView(url: URL) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Share a file")
                    .font(.system(size: 21, weight: .bold))
                    .foregroundStyle(.primary)
                Text(url.lastPathComponent)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }

            VStack(spacing: 0) {
                chooserRow(
                    icon: "wifi",
                    title: "Local network",
                    subtitle: "Same Wi-Fi, up to 200 MiB. Stops on close."
                ) {
                    vm.shareLocalNetwork(url: url)
                }
                rowDivider
                chooserRow(
                    icon: "icloud.and.arrow.up",
                    title: "Internet",
                    subtitle: "Uploads over HTTPS to a public host (up to 2 GB)."
                ) {
                    vm.shareInternet(url: url)
                }
            }
            .background(cardFill, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .strokeBorder(cardBorder, lineWidth: 1)
            )
            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))

            secondaryPillButton("Cancel") {
                vm.goHome()
            }
        }
    }

    private func uploadingView(url: URL) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Uploading file")
                    .font(.system(size: 21, weight: .bold))
                    .foregroundStyle(.primary)
                Text(url.lastPathComponent)
                    .font(.system(size: 13))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }

            if let err = vm.uploadError {
                errorBanner(err)
            } else {
                VStack(alignment: .leading, spacing: 8) {
                    if let fraction = vm.uploadFraction {
                        ProgressView(value: fraction)
                            .progressViewStyle(.linear)
                    } else {
                        ProgressView()
                            .progressViewStyle(.linear)
                    }
                    Text(vm.uploadStatus)
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                }
            }

            secondaryPillButton(vm.uploadError == nil ? "Cancel upload" : "Back") {
                vm.cancelUpload()
            }
        }
    }

    private var wifiView: some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Share Wi-Fi")
                    .font(.system(size: 21, weight: .bold))
                    .foregroundStyle(.primary)
                Text("Let another device join your Wi-Fi network.")
                    .font(.system(size: 13))
                    .foregroundStyle(.secondary)
            }

            if vm.wifiLoading {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("Detecting current Wi-Fi...")
                        .font(.system(size: 13))
                        .foregroundStyle(.secondary)
                }
            } else {
                VStack(alignment: .leading, spacing: 10) {
                    if !vm.wifiEditingSSID && !vm.wifiSSID.isEmpty {
                        HStack(spacing: 10) {
                            Image(systemName: "wifi")
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(Color.accentColor)
                            VStack(alignment: .leading, spacing: 1) {
                                Text(vm.wifiSSID)
                                    .font(.system(size: 13.5, weight: .semibold))
                                    .foregroundStyle(.primary)
                                Text(vm.wifiSecurity)
                                    .font(.system(size: 11))
                                    .foregroundStyle(.secondary)
                            }
                            Spacer()
                            Button("Edit") {
                                vm.wifiEditingSSID = true
                            }
                            .font(.system(size: 12, weight: .medium))
                            .buttonStyle(.plain)
                            .foregroundStyle(Color.accentColor)
                        }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 9)
                        .background(cardFill, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .strokeBorder(cardBorder, lineWidth: 1)
                        )
                    } else {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Network name (SSID)")
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(.secondary)
                            TextField("Wi-Fi name", text: $vm.wifiSSID)
                                .textFieldStyle(.plain)
                                .font(.system(size: 14))
                                .padding(.horizontal, 12)
                                .padding(.vertical, 8)
                                .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                                        .strokeBorder(Color.primary.opacity(0.14), lineWidth: 1)
                                )
                        }
                    }

                    if vm.wifiNeedsPassword {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("Password (\(vm.wifiSecurity))")
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(.secondary)
                            HStack(spacing: 6) {
                                Group {
                                    if vm.wifiShowPassword {
                                        TextField("Enter Wi-Fi password", text: $vm.wifiPassword)
                                    } else {
                                        SecureField("Enter Wi-Fi password", text: $vm.wifiPassword)
                                    }
                                }
                                .textFieldStyle(.plain)
                                .font(.system(size: 14))
                                .onSubmit {
                                    vm.createWifiQR()
                                }

                                Button {
                                    vm.wifiShowPassword.toggle()
                                } label: {
                                    Image(systemName: vm.wifiShowPassword ? "eye.slash" : "eye")
                                        .font(.system(size: 12, weight: .medium))
                                        .foregroundStyle(.secondary)
                                }
                                .buttonStyle(.plain)
                                .help(vm.wifiShowPassword ? "Hide password" : "Show password")
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 8)
                            .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: 10, style: .continuous)
                                    .strokeBorder(Color.accentColor.opacity(0.75), lineWidth: 1.5)
                            )

                            Toggle("Remember password for this network", isOn: $vm.wifiRememberPassword)
                                .toggleStyle(.checkbox)
                                .font(.system(size: 11.5))
                                .foregroundStyle(.secondary)
                        }
                    }

                    if let err = vm.wifiError {
                        errorBanner(err)
                    }
                }
            }

            HStack(spacing: 10) {
                secondaryPillButton("Cancel") {
                    vm.goHome()
                }
                primaryPillButton("Create QR code") {
                    vm.createWifiQR()
                }
                .disabled(vm.wifiLoading || vm.wifiSSID.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        }
    }

    private func resultView(qr: QRResult) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 4) {
                Text("QR code ready")
                    .font(.system(size: 21, weight: .bold))
                    .foregroundStyle(.primary)
                Text(qr.activeShare ? "Sharing on local Wi-Fi until panel closes." : "Scan this code with your phone camera.")
                    .font(.system(size: 13))
                    .foregroundStyle(.secondary)
            }

            HStack {
                Spacer()
                if let nsImage = QRRenderer.image(from: qr.matrix) {
                    Image(nsImage: nsImage)
                        .interpolation(.none)
                        .resizable()
                        .scaledToFit()
                        .frame(width: 176, height: 176)
                        .padding(12)
                        .background(Color.white, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
                        .shadow(color: Color.black.opacity(0.12), radius: 10, x: 0, y: 4)
                }
                Spacer()
            }

            Text(qr.caption)
                .font(.system(size: 12))
                .foregroundStyle(.secondary)
                .lineLimit(2)
                .truncationMode(.middle)
                .frame(maxWidth: .infinity, alignment: .center)
                .multilineTextAlignment(.center)

            if qr.activeShare && qr.interfaces.count > 1 {
                HStack {
                    Spacer()
                    Menu {
                        ForEach(qr.interfaces) { iface in
                            Button {
                                vm.switchLANInterface(ip: iface.ip, current: qr)
                            } label: {
                                if iface.ip == qr.selectedIP {
                                    Label("\(iface.label) (\(iface.ip))", systemImage: "checkmark")
                                } else {
                                    Text("\(iface.label) (\(iface.ip))")
                                }
                            }
                        }
                    } label: {
                        Label("Change network", systemImage: "network")
                            .font(.system(size: 12, weight: .medium))
                    }
                    .menuStyle(.borderlessButton)
                    .fixedSize()
                    Spacer()
                }
            }

            HStack(spacing: 10) {
                primaryPillButton(vm.copiedFeedback ? "Copied!" : "Copy QR code") {
                    vm.copyQRImage(qr)
                }
                secondaryPillButton("Save PNG") {
                    vm.saveQRPNG(qr)
                }
            }

            if qr.activeShare {
                Button(role: .destructive) {
                    vm.stopSharing()
                } label: {
                    Text("Stop LAN sharing")
                        .font(.system(size: 12, weight: .medium))
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.plain)
                .foregroundStyle(.red)
            }
        }
    }

    private func errorBanner(_ message: String) -> some View {
        HStack(spacing: 8) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.system(size: 12))
                .foregroundStyle(.red)
            Text(message)
                .font(.system(size: 12))
                .foregroundStyle(.primary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.red.opacity(0.14), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(Color.red.opacity(0.28), lineWidth: 1)
        )
    }

    @ViewBuilder
    private func primaryPillButton(_ title: String, action: @escaping () -> Void) -> some View {
        #if compiler(>=6.2)
        if #available(macOS 26.0, *) {
            Button(action: action) {
                Text(title)
                    .font(.system(size: 13, weight: .semibold))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 6)
            }
            .buttonStyle(.glassProminent)
            .tint(.accentColor)
        } else {
            fallbackPrimaryPillButton(title, action: action)
        }
        #else
        fallbackPrimaryPillButton(title, action: action)
        #endif
    }

    private func fallbackPrimaryPillButton(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(.white)
                .frame(maxWidth: .infinity)
                .padding(.vertical, 9)
                .background(Color.accentColor, in: Capsule())
        }
        .buttonStyle(.plain)
    }

    @ViewBuilder
    private func secondaryPillButton(_ title: String, action: @escaping () -> Void) -> some View {
        #if compiler(>=6.2)
        if #available(macOS 26.0, *) {
            Button(action: action) {
                Text(title)
                    .font(.system(size: 13, weight: .medium))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 6)
            }
            .buttonStyle(.glass)
        } else {
            fallbackSecondaryPillButton(title, action: action)
        }
        #else
        fallbackSecondaryPillButton(title, action: action)
        #endif
    }

    private func fallbackSecondaryPillButton(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(.primary)
                .frame(maxWidth: .infinity)
                .padding(.vertical, 9)
                .background(Color.primary.opacity(0.08), in: Capsule())
        }
        .buttonStyle(.plain)
    }
}
