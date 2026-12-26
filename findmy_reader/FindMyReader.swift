// Read-only: writes the text the Find My app is showing to a JSON file.
// Usage: open -W -a FindMyReader.app --args /path/to/out.json
// It never clicks, types, or looks at any other app. It lives in its own app
// bundle so the Accessibility permission covers only this, not all of Python.
import AppKit
import ApplicationServices

let out = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : ""

func finish(_ status: String, _ nodes: [[String: Any]] = []) -> Never {
    let doc: [String: Any] = ["status": status, "ts": Date().timeIntervalSince1970, "nodes": nodes]
    if !out.isEmpty, let data = try? JSONSerialization.data(withJSONObject: doc) {
        let tmp = out + ".tmp"
        FileManager.default.createFile(atPath: tmp, contents: data,
                                       attributes: [.posixPermissions: 0o600])
        rename(tmp, out)
    }
    exit(status == "ok" ? 0 : 1)
}

let prompt = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
guard AXIsProcessTrustedWithOptions(prompt) else { finish("no_accessibility_permission") }
guard let app = NSRunningApplication.runningApplications(
    withBundleIdentifier: "com.apple.findmy").first else { finish("findmy_not_running") }

func attr(_ e: AXUIElement, _ name: String) -> CFTypeRef? {
    var v: CFTypeRef?
    return AXUIElementCopyAttributeValue(e, name as CFString, &v) == .success ? v : nil
}

var nodes: [[String: Any]] = []
func walk(_ e: AXUIElement, _ depth: Int) {
    if depth > 40 || nodes.count > 5000 { return }
    var n: [String: Any] = ["depth": depth]
    for (key, name) in [("role", kAXRoleAttribute), ("title", kAXTitleAttribute),
                        ("value", kAXValueAttribute), ("desc", kAXDescriptionAttribute),
                        ("id", kAXIdentifierAttribute)] {
        if let s = attr(e, name) as? String, !s.isEmpty { n[key] = s }
    }
    nodes.append(n)
    for c in (attr(e, kAXChildrenAttribute) as? [AXUIElement]) ?? [] { walk(c, depth + 1) }
}

let root = AXUIElementCreateApplication(app.processIdentifier)
AXUIElementSetMessagingTimeout(root, 5)
let windows = (attr(root, kAXWindowsAttribute) as? [AXUIElement]) ?? []
if windows.isEmpty { finish("findmy_no_window") }
for w in windows { walk(w, 0) }
finish("ok", nodes)
