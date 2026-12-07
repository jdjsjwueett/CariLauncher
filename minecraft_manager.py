import json
import urllib.request


MANIFEST_URL = (
    "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
)


class MinecraftManager:

    def get_versions(self):
        try:
            request = urllib.request.Request(
                MANIFEST_URL,
                headers={"User-Agent": "CariLauncher/1.0"}
            )

            with urllib.request.urlopen(request, timeout=20) as response:
                manifest = json.loads(response.read().decode("utf-8"))

            versions = []

            for version in manifest["versions"]:
                if version["type"] == "release":
                    versions.append({
                        "id": version["id"],
                        "type": "release",
                        "url": version["url"],
                        "releaseTime": version["releaseTime"]
                    })

            return versions

        except Exception as error:
            print("Minecraft versions error:", error)
            return []

    def get_version_names(self):
        return [
            version["id"]
            for version in self.get_versions()
        ]
