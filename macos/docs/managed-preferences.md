# Managed preferences for administrators

An organization can use a configuration profile to control the app on a Mac.
The profile sets keys in the preference domain of the app,
`org.tunaos.MediaWriter`. That domain is the bundle ID of the app. The keys
have the same names and meanings as the Group Policy settings on Windows.

## Keys

| Key | Type | Effect |
|---|---|---|
| `DisableMigrate` | Boolean | `true` turns off **Move This Computer to a New System**. The app shows the choice as disabled, with the text "Turned off by your organization." |
| `DisableWriteMedia` | Boolean | `true` turns off **Write a USB Installer**. The app also refuses `tunaos-media-writer://` links, with the same text. |
| `AllowedImages` | Array of strings | Each string is a catalog ID, such as `bonito-gnome`, or an exact image reference. An empty or absent array sets no limit. Otherwise the app offers only the images in the array. |
| `DefaultImage` | String | The catalog ID that the app shows first in the list. The app ignores this key when `AllowedImages` does not allow the image. |

When both `DisableMigrate` and `DisableWriteMedia` are `true`, the app shows
one screen only. That screen tells the user that the organization turned off
the app.

The catalog IDs come from the shared catalog, `catalog/catalog.json`. The app
uses only the entries for Apple Silicon Macs. The `id` field of each entry in
`macos-app/Bootsahi/Sources/Bootsahi/Resources/catalog.json` gives the IDs
that the app knows.

## How the app reads the keys

The app reads the keys one time, when it starts. A key counts only when a
profile forces it. The app asks macOS with
`UserDefaults.objectIsForced(forKey:)`. Thus a value from `defaults write`
has no effect. A user cannot unlock a mode with a command.

A forced key with the wrong type has no effect. For example, the string `"1"`
does not turn off a mode. Use `<true/>` for a Boolean key.

When the profile forces one or more keys, the app shows the note "Managed by
your organization". Quit and open the app again after a profile change.

## Make a sample profile

The script `scripts/make-mobileconfig.py` writes a sample profile. It reads
the app ID and the product name from `brand/brand.json` at the root of the
repository. Each key in the sample has a comment and a neutral value. With
these values, the profile turns off nothing and sets no image limit.

```sh
python3 scripts/make-mobileconfig.py --out media-writer.mobileconfig
python3 scripts/make-mobileconfig.py --format plist --out media-writer.plist
```

The `mobileconfig` format is a full configuration profile. Its payload type is
the app's preference domain. The `plist` format holds only the keys. Some MDM
tools ask for a preference domain and a property list, and this format is for
them.

Edit the values before you deploy the file. Keep the file valid with
`plutil -lint media-writer.mobileconfig` on a Mac.

## Deploy with Jamf Pro

1. Make the `plist` file with the script, and edit the values.
2. In Jamf Pro, go to **Computers** > **Configuration Profiles** and click **New**.
3. Give the profile a name. Set the level to **Computer Level**.
4. Open the **Application & Custom Settings** payload and click **Upload**.
5. Type `org.tunaos.MediaWriter` as the preference domain.
6. Upload the `plist` file.
7. Set the scope on the **Scope** tab, and click **Save**.

You can also upload the `mobileconfig` file. Click **Upload** on the
**Configuration Profiles** page.

## Deploy with Microsoft Intune

1. Make the `plist` file with the script, and edit the values.
2. In the Intune admin center, go to **Devices** > **macOS** > **Configuration**.
3. Click **Create** > **New Policy**.
4. Select the profile type **Templates**, then the template **Preference file**.
5. Type `org.tunaos.MediaWriter` as the preference domain name.
6. Upload the `plist` file.
7. Assign the profile to a group, and click **Create**.

## Deploy with Kandji

1. Make the `mobileconfig` file with the script, and edit the values.
2. In Kandji, go to **Library** and click **Add New**.
3. Select **Custom Profile** and click **Add & Configure**.
4. Upload the `mobileconfig` file.
5. Assign the profile to a Blueprint, and click **Save**.

## Examine a Mac

After the MDM installs the profile, open **System Settings** > **Privacy &
Security** > **Profiles**. The profile must show in the list. Then run this
command in Terminal:

```sh
defaults read "/Library/Managed Preferences/org.tunaos.MediaWriter"
```

The output must show the keys from your profile. Open the app and examine the
mode chooser.
