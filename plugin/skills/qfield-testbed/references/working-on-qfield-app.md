# Working on QField (the app)

| Target | Component | Needs |
|---|---|---|
| Android emulator | `qfield-android` | Docker and `/dev/kvm` (`qft doctor --require qfield-android`) |
| Linux desktop | `qfield-desktop` | a display; release AppImages only |
| iOS Simulator | `qfield-ios` | a macOS host configured in `ios_hosts` (`qft docs components/qfield-ios`) |

```sh
qft --json doctor --require qfield-android
qft --json deployment ensure rel qfield-android=release           # QField's latest release, with QFieldCloud
qft --json deployment ensure fix qfield-android=artifact:BRANCH   # the CI build of a pushed branch
qft --json deployment ensure big qfield-android=. --timeout 6h    # builds this checkout
```

- Version sources: `release` or `release:vX.Y.Z` (fast), `artifact:<ref>` (the `android.yml` CI build of a pushed ref; needs
  `gh` logged in), a path (QField's Docker build: **hours and tens of GiB** the first time — ask the
  user before choosing it).
- The app is installed and pointed at the deployment's QFieldCloud (`http://10.0.2.2:8000/` inside the
  emulator) with the test account's username; the password is typed in the app.
- `data.components.qfield-android.adb` is the `adb` command line for the emulator: run it as
  `qft --json deployment run NAME -- docker exec <container> adb shell pidof PACKAGE`, words written out
  (not `$QFT_QFIELD_ANDROID_ADB`, which only exists inside the command); PACKAGE is `package`, next to `adb`. Install, `logcat`, screenshots
  (`exec-out screencap -p`), input events; `adb shell su 0 cat <settings_file>` shows the app's settings.
- A human can watch and drive it: `qft deployment launch NAME android` opens noVNC.

Details: `qft docs components/qfield-android`, `components/qfield-desktop`, `components/qfield-ios`.
