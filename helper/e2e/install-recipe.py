# Run inside the installer's Flatpak sandbox in a live session: print the
# recipe that the installer's own code makes for these choices. The wizard's
# pages are not clicked; this is what they would have collected.
import json
import sys

sys.path.insert(1, "/app/share/bootc-installer")

from bootc_installer.utils.processor import Processor
from bootc_installer.utils.recipe import RecipeLoader

finals = [
    {"disk": {"auto": {"disk": "/dev/vda"}}},
    {"encryption": {"use_encryption": False, "encryption_key": ""}},
    {"user": {"username": "proof", "fullname": "Install Proof",
              "password": "proof-pass-1", "groups": ["wheel"]}},
]
print(json.dumps(Processor.gen_install_recipe("", finals, RecipeLoader().raw)))
