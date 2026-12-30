"""What tests/ui adds to Playwright's Chromium command line, in a module of
its own so tests/test_ui_browser_guard.py can check it without a browser.

One thing: `TcpPortRandomizationWin`, off. Chromium on Windows 11 22H2 and
Server 2025 (the nightly's runner) picks a random local port for every
connection, and now and then one fails with net::ERR_NO_BUFFER_SPACE, with
nothing wrong in the page or the server (crbug.com/572515601,
microsoft/playwright#43545). The app is some fifty ES modules, so one lost
request is a blank page: a different test each night timed out waiting for
its first row (#580).

Chromium reads only the LAST `--disable-features` it is given, so naming
one feature would switch Playwright's own list back on. Hence the copy.
Playwright 1.65 has the feature in its list; the guard test fails when the
pin reaches a version that does, and then this file goes.
"""

# Playwright 1.64.1's `disabledFeatures`, in its order.
PLAYWRIGHT_DISABLED = [
    "AvoidUnnecessaryBeforeUnloadCheckSync",
    "DestroyProfileOnBrowserClose",
    "DialMediaRouteProvider",
    "GlobalMediaControls",
    "HttpsUpgrades",
    "LensOverlay",
    "MediaRouter",
    "PaintHolding",
    "ThirdPartyStoragePartitioning",
    "BlockOriginHeaderModificationOnRedirect",
    "AvoidCorsURLLoaderRestartOnRedirect",
    "Translate",
    "AutoDeElevate",
    "OptimizationHints",
    "NetworkTimeServiceQuerying",
    "AimEnabled",
    "msForceBrowserSignIn",
    "msEdgeUpdateLaunchServicesPreferredVersion",
]

LAUNCH_ARGS = ["--disable-features=" + ",".join([*PLAYWRIGHT_DISABLED, "TcpPortRandomizationWin"])]
