# Run inside the installer's Flatpak sandbox in a live session: print the
# recipe that the installer's own code makes for these choices. The wizard's
# pages are not clicked; this is what they would have collected.
import glob
import json
import os
import sys

# The package's folder carries the app's build name, so find it.
found = glob.glob("/app/share/*/bootc_installer")
if not found:
    sys.exit("no bootc_installer package under /app/share")
sys.path.insert(1, os.path.dirname(found[0]))

from bootc_installer.utils.processor import Processor
from bootc_installer.utils.recipe import RecipeLoader

finals = [
    {"disk": {"auto": {"disk": "/dev/vda"}}},
    {"encryption": {"use_encryption": False, "encryption_key": ""}},
    {"user": {"username": "proof", "fullname": "Install Proof",
              "password": "proof-pass-1", "groups": ["wheel"]}},
]
print(json.dumps(Processor.gen_install_recipe("", finals, RecipeLoader().raw)))
