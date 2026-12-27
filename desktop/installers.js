// How the app is packaged: `npm run dist`. The file is not called electron-builder.js:
// Windows would run it in place of that program. With a certificate in CSC_LINK the Mac
// app is signed and notarized for others to open; without one it is only signed for
// this computer ("-"), which macOS asks about before it starts for the first time.
const signed = Boolean(process.env.CSC_LINK);
// GitHub gives a secret that is not set as an empty text, which is taken for a path.
if (!signed) delete process.env.CSC_LINK;
// Azure Artifact Signing signs the Windows app: `publisherName`, `endpoint`,
// `codeSigningAccountName` and `certificateProfileName`, as JSON.
const windowsSigning = process.env.WINDOWS_SIGNING && JSON.parse(process.env.WINDOWS_SIGNING);

export default {
  appId: "no.sintef.makker",
  artifactName: "Makker-${os}-${arch}.${ext}",
  directories: { output: "dist", buildResources: "assets" },
  files: ["src", "assets/icon.png"],
  npmRebuild: false, // nothing here is compiled
  // The install scripts, which set Makker up on a computer without it.
  extraResources: [{ from: "../docs", to: ".", filter: ["install.sh", "install.ps1"] }],
  electronLanguages: ["en", "en-US"],
  electronFuses: {
    runAsNode: false,
    enableNodeOptionsEnvironmentVariable: false,
    enableEmbeddedAsarIntegrityValidation: true,
    onlyLoadAppFromAsar: true,
    // Setting these breaks the signature Electron comes with, and a pull request's
    // build is not signed again: without one macOS does not start it.
    resetAdHocDarwinSignature: true,
  },
  mac: {
    icon: "assets/icon-mac.png",
    category: "public.app-category.developer-tools",
    target: ["dmg", "zip"], // the zip is what an update downloads
    identity: signed ? undefined : "-",
    hardenedRuntime: signed,
    notarize: signed,
  },
  dmg: { title: "Makker" },
  win: { icon: "assets/icon.png", target: "nsis", azureSignOptions: windowsSigning || undefined },
  linux: {
    icon: "assets/icon.png",
    category: "Science",
    maintainer: "SINTEF",
    synopsis: "An AI agent for computational science",
    syncDesktopName: true, // so that a desktop knows whose window it is
    target: ["AppImage", "deb"],
  },
  // The one library Electron needs that the package does not name, by its new name and its old.
  deb: { fpm: ["--depends=libasound2t64 | libasound2"] },
  toolsets: { appimage: "1.0.3" }, // the older one needs FUSE 2, which Ubuntu lacks
  detectUpdateChannel: false, // a pre-release is updated to the release that follows it
  publish: { provider: "github", owner: "SINTEF-agentlab", repo: "makker" },
};
