import pathlib
import unittest
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[1]
PUBLIC_TEXT = [
    ROOT / "README.md",
    ROOT / "UNRAID.md",
    ROOT / "MAINTAINERS.md",
    ROOT / "compose.yaml",
    ROOT / ".env.example",
    ROOT / "templates" / "folderframe.xml",
    ROOT / "ca_profile.xml",
    ROOT / "Dockerfile",
    ROOT / "Caddyfile",
    ROOT / "docker-entrypoint.sh",
    ROOT / "thumbnail_worker.py",
    ROOT / "transcode_service.py",
    ROOT / "service_runner.py",
    ROOT / "config_editor.py",
    ROOT / "hidden_files.py",
    ROOT / "TRANSCODING.md",
]
PRIVATE_MARKERS = (
    "grogpool",
    "/mnt/user/1/",
    "3e019c86-88d1-4b53-ac3c-2b03c9ee041f",
    "test-media",
    "folderframe-test",
)
UNRAID_OVERRIDES = {
    "Source Label": "FOLDERFRAME_SOURCE_LABEL",
    "Starting View": "FOLDERFRAME_STARTING_VIEW",
    "Default Sort": "FOLDERFRAME_DEFAULT_SORT",
    "Slideshow Interval": "FOLDERFRAME_SLIDESHOW_INTERVAL",
    "Image Display Mode": "FOLDERFRAME_IMAGE_MODE",
    "Start Automatically": "FOLDERFRAME_AUTOPLAY",
    "Shuffle by Default": "FOLDERFRAME_SHUFFLE",
    "Gallery Refresh Interval": "FOLDERFRAME_GALLERY_REFRESH_INTERVAL",
    "Embed Refresh Interval": "FOLDERFRAME_EMBED_REFRESH_INTERVAL",
    "Remember Browser Preferences": "FOLDERFRAME_REMEMBER_PREFERENCES",
}
WORKER_OVERRIDES = {
    "Enable Deployment Editing": ("FOLDERFRAME_CONFIG_EDITOR", "false"),
    "Manual Refresh": ("FOLDERFRAME_MANUAL_REFRESH", "true"),
}
THUMBNAIL_OVERRIDES = {
    "Video Thumbnails": ("FOLDERFRAME_VIDEO_THUMBNAILS", "true"),
    "Generate Thumbnails": ("FOLDERFRAME_THUMBNAILS", "true"),
    "Persistent Media Manifest": ("FOLDERFRAME_MANIFEST", "true"),
    "Library Scan Interval": ("FOLDERFRAME_THUMBNAIL_INTERVAL", "3600"),
}
TRANSCODE_OVERRIDES = {
    "Video Compatibility Fallback": ("FOLDERFRAME_VIDEO_TRANSCODE", "true"),
    "Maximum Transcodes": ("FOLDERFRAME_TRANSCODE_JOBS", "2"),
    "Threads per Transcode": ("FOLDERFRAME_TRANSCODE_THREADS", "2"),
}


class PublicMetadataTests(unittest.TestCase):
    def test_public_files_have_no_local_setup_markers(self):
        for path in PUBLIC_TEXT:
            text = path.read_text(encoding="utf-8").lower()
            for marker in PRIVATE_MARKERS:
                with self.subTest(path=path.name, marker=marker):
                    self.assertNotIn(marker, text)

    def test_unraid_template_is_general_and_safe(self):
        root = ET.parse(ROOT / "templates" / "folderframe.xml").getroot()
        self.assertEqual(root.findtext("Repository"), "ghcr.io/the-grog/folderframe-deployment:stable")
        self.assertEqual(root.findtext("Privileged"), "false")
        configs = {node.attrib["Name"]: node.attrib for node in root.findall("Config")}
        self.assertEqual(configs["Media Folder"]["Target"], "/media/Library")
        self.assertEqual(configs["Media Folder"]["Mode"], "ro")
        self.assertIn("Do not mount anything at /media itself", configs["Media Folder"]["Description"])
        self.assertEqual(configs["Media Folder"]["Default"], "")
        self.assertEqual(configs["Web Port"]["Target"], "8080")
        self.assertEqual(configs["Appdata Configuration"]["Target"], "/config")
        self.assertEqual(configs["Appdata Configuration"]["Mode"], "rw")
        self.assertEqual(
            configs["Appdata Configuration"]["Default"],
            "/mnt/user/appdata/folderframe",
        )

    def test_unraid_template_has_exact_supported_overrides(self):
        root = ET.parse(ROOT / "templates" / "folderframe.xml").getroot()
        configs = {node.attrib["Name"]: node.attrib for node in root.findall("Config")}
        actual = {
            name: attrs["Target"]
            for name, attrs in configs.items()
            if attrs["Type"] == "Variable" and name not in WORKER_OVERRIDES and name not in THUMBNAIL_OVERRIDES and name not in TRANSCODE_OVERRIDES
        }
        origin = configs["Public HTTPS Origin"]
        self.assertEqual(actual.pop("Public HTTPS Origin"), "FOLDERFRAME_PUBLIC_ORIGIN")
        self.assertEqual(origin["Default"], "")
        self.assertEqual(origin["Required"], "false")
        self.assertEqual(actual, UNRAID_OVERRIDES)
        for name in UNRAID_OVERRIDES:
            with self.subTest(name=name):
                self.assertEqual(configs[name]["Default"], "")
                self.assertEqual(configs[name]["Required"], "false")
        for name, (target, default) in WORKER_OVERRIDES.items():
            with self.subTest(name=name):
                self.assertEqual(configs[name]["Target"], target)
                self.assertEqual(configs[name]["Default"], default)
                self.assertEqual(configs[name]["Required"], "true")
        for name, (target, default) in THUMBNAIL_OVERRIDES.items():
            with self.subTest(name=name):
                self.assertEqual(configs[name]["Target"], target)
                self.assertEqual(configs[name]["Default"], default)
        for name, (target, default) in TRANSCODE_OVERRIDES.items():
            with self.subTest(name=name):
                self.assertEqual(configs[name]["Target"], target)
                self.assertEqual(configs[name]["Default"], default)
                self.assertEqual(configs[name]["Required"], "true")

    def test_community_apps_profile_is_complete(self):
        root = ET.parse(ROOT / "ca_profile.xml").getroot()
        self.assertTrue((root.findtext("Profile") or "").strip())
        self.assertTrue((root.findtext("Icon") or "").startswith("https://"))
        self.assertTrue((root.findtext("WebPage") or "").startswith("https://"))

    def test_compose_uses_persistent_config_and_read_only_media(self):
        text = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        self.assertIn("source: ${MEDIA_LIBRARY_PATH:?", text)
        self.assertIn("target: /media/Library", text)
        self.assertNotIn("target: /media\n", text)
        self.assertIn("read_only: true", text)
        self.assertIn("source: ${CONFIG_PATH:-./config}", text)
        self.assertIn("target: /config", text)
        for variable in UNRAID_OVERRIDES.values():
            with self.subTest(variable=variable):
                self.assertIn(f"{variable}:", text)
        self.assertIn('FOLDERFRAME_THUMBNAILS: "${FOLDERFRAME_THUMBNAILS:-true}"', text)
        self.assertIn('FOLDERFRAME_PUBLIC_ORIGIN: "${FOLDERFRAME_PUBLIC_ORIGIN:-}"', text)
        self.assertIn('FOLDERFRAME_VIDEO_THUMBNAILS: "${FOLDERFRAME_VIDEO_THUMBNAILS:-true}"', text)
        self.assertIn('FOLDERFRAME_MANIFEST: "${FOLDERFRAME_MANIFEST:-true}"', text)
        self.assertIn('FOLDERFRAME_THUMBNAIL_INTERVAL: "${FOLDERFRAME_THUMBNAIL_INTERVAL:-3600}"', text)
        for variable, default in {**WORKER_OVERRIDES, **TRANSCODE_OVERRIDES}.values():
            with self.subTest(variable=variable):
                self.assertIn(f'{variable}: "${{{variable}:-{default}}}"', text)
        self.assertNotIn("privileged:", text)

    def test_readme_documents_docker_hub_as_an_additional_official_source(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("https://hub.docker.com/r/thegrog/folderframe", text)
        self.assertIn("docker pull thegrog/folderframe:stable", text)
        self.assertIn("docker pull thegrog/folderframe:latest", text)
        self.assertIn("ghcr.io/the-grog/folderframe-deployment:stable", text)
    def test_container_serves_generated_config(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
        publish_workflow = (ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8")
        caddyfile = (ROOT / "Caddyfile").read_text(encoding="utf-8")
        entrypoint = (ROOT / "docker-entrypoint.sh").read_text(encoding="utf-8")
        self.assertIn('VOLUME ["/config"]', dockerfile)
        self.assertIn('ENTRYPOINT ["/usr/bin/folderframe-entrypoint"]', dockerfile)
        self.assertIn("handle /folderframe.config.json", caddyfile)
        self.assertIn("handle_path /thumbnails/*", caddyfile)
        self.assertIn("FOLDERFRAME_THUMBNAIL_PATH:/config/thumbnails", caddyfile)
        self.assertIn("handle /folderframe-data/library.json", caddyfile)
        self.assertIn("handle /folderframe-data/worker-status.json", caddyfile)
        self.assertIn("rewrite * /worker-status.json", caddyfile)
        self.assertIn("rewrite * /library.json", caddyfile)
        self.assertIn("handle_path /folderframe-data/library.d/*", caddyfile)
        self.assertIn("handle_path /folderframe-data/exif.d/*", caddyfile)
        self.assertNotIn("handle_path /config/*", caddyfile)
        self.assertIn("root * /run/folderframe", caddyfile)
        self.assertIn("config_dir=/config", entrypoint)
        self.assertIn('persistent_config="$config_dir/folderframe.config.json"', entrypoint)
        self.assertIn("runtime_dir=/run/folderframe", entrypoint)
        self.assertIn('runtime_config="$runtime_dir/folderframe.config.json"', entrypoint)
        for variable in UNRAID_OVERRIDES.values():
            with self.subTest(variable=variable):
                self.assertIn(variable, entrypoint)
        self.assertIn("rm -rf /media/cdrom /media/floppy /media/usb", dockerfile)
        self.assertIn("FOLDERFRAME_THUMBNAILS", entrypoint)
        self.assertIn("FOLDERFRAME_MANIFEST", entrypoint)
        self.assertIn("config_editor.py", entrypoint)
        for asset in ("config_editor.py", "hidden_files.py", "upstream/options.js"):
            self.assertIn(asset, dockerfile)
            self.assertIn("!" + asset, dockerignore)
        self.assertIn("service_runner.py", entrypoint)
        self.assertIn("thumbnail_worker.py", (ROOT / "service_runner.py").read_text())
        self.assertIn("COPY upstream/generate_thumbnails.py", dockerfile)
        self.assertIn("upstream/docs/images/folderframe-logo-back.png", dockerfile)
        self.assertIn("!upstream/docs/images/folderframe-logo-back.png", dockerignore)
        smoke_workflow = (ROOT / "scripts" / "smoke_container.sh").read_text(encoding="utf-8")
        self.assertIn("docs/images/folderframe-logo-back.png", smoke_workflow)
        self.assertIn("pillow-heif==1.5.0", dockerfile)


if __name__ == "__main__":
    unittest.main()
