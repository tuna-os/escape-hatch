// The install helper: a launch daemon that runs the asahi-installer backend
// as root for the app. launchd starts it when the app connects.
// See docs/adr/0002-elevated-install-backend.md.
import Foundation
import InstallHelperCore

setvbuf(stdout, nil, _IOLBF, 0)
signal(SIGPIPE, SIG_IGN)

func stop(_ text: String) -> Never {
    FileHandle.standardError.write(Data("install helper: \(text)\n".utf8))
    exit(1)
}

guard geteuid() == 0 else { stop("needs root; launchd starts it") }
// Without a Team ID, "our app" has no meaning, so there is nothing to trust.
guard let team = CodeIdentity.ownTeamID(),
      let appRule = CodeIdentity.requirement(identifier: InstallHelperNames.appIdentifier, teamID: team)
else { stop("this build has no Developer ID signature") }

// App.app/Contents/MacOS/<helper>
let app = Bundle.main.executableURL!.resolvingSymlinksInPath()
    .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()

let service = InstallHelperService(steps: .init(
    authorize: InstallAuthorization.check,
    stage: {
        try StagedApp.make(from: app, in: URL(fileURLWithPath: "/private/var/db")) {
            try CodeIdentity.verify(bundle: $0, requirement: appRule)
        }
    },
    writeConfig: EFIConfigFile.write(_:efiPartUUID:),
    keepLog: { staged in
        // The backend asks people to attach this log to a bug report.
        let fm = FileManager.default
        let logs = URL(fileURLWithPath: "/Library/Logs/EscapeHatch")
        let name = "installer-\(Int(Date().timeIntervalSince1970)).log"
        try? fm.createDirectory(at: logs, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o750])
        try? fm.copyItem(at: staged.work.appendingPathComponent("installer.log"), to: logs.appendingPathComponent(name))
    },
    keepAwake: true))

let listener = NSXPCListener(machServiceName: InstallHelperNames.machService)
listener.setConnectionCodeSigningRequirement(appRule)
listener.delegate = service
listener.activate()

// Do not stay as a root process without work. launchd starts it again.
let idle = DispatchSource.makeTimerSource(queue: .main)
idle.schedule(deadline: .now() + 60, repeating: 60)
idle.setEventHandler { if service.isIdle() { exit(0) } }
idle.activate()
dispatchMain()
