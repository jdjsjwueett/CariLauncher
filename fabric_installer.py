import json
import urllib.request
from pathlib import Path


class FabricInstaller:

    API = "https://meta.fabricmc.net/v2"

    def __init__(self, minecraft_dir):
        self.minecraft_dir = Path(minecraft_dir)

    def install(self, mc_version, loader_version):
        url = (
            f"{self.API}/versions/loader/"
            f"{mc_version}/{loader_version}/profile/json"
        )

        request = urllib.request.Request(
            url,
            headers={"User-Agent": "CariLauncher/1.0"}
        )

        with urllib.request.urlopen(request, timeout=30) as response:
            profile = json.loads(response.read().decode("utf-8"))

        version_id = profile["id"]
        versions_dir = self.minecraft_dir / "versions" / version_id
        versions_dir.mkdir(parents=True, exist_ok=True)

        json_path = versions_dir / f"{version_id}.json"

        with open(json_path, "w", encoding="utf-8") as file:
            json.dump(profile, file, indent=2)

        return version_id
