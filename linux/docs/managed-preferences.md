# Managed preferences for administrators

An organization can use one file to control the app on a Linux computer:

```
/etc/tunaos-media-writer/policy.json
```

The keys have the same names and meanings as in the
[macOS app](../../macos/docs/managed-preferences.md) and the Group Policy
settings on Windows.

## Keys

| Key | Type | Effect |
|---|---|---|
| `DisableMigrate` | Boolean | `true` turns off **Move This Computer to a New System**. The app shows the choice as disabled, with the text "Turned off by your organization." It refuses `--migrate` and migrate links with the same text. |
| `DisableWriteMedia` | Boolean | `true` turns off **Write a USB Installer**. The app shows the choice as disabled, with the same text. It also refuses `--target`, `tunaos-media-writer://build` links and request files. |
| `AllowedImages` | Array of strings | Each string is an exact image reference, a Linux target ID such as `yellowfin:kde:linux/amd64`, or a catalog ID such as `bonito-gnome`. An empty or absent array sets no limit. Otherwise the app offers and accepts only these images. |
| `DefaultImage` | String | The image that the app selects first, in the same three forms. The app ignores this key when it does not offer the image or `AllowedImages` does not allow it. In the write mode it selects a desktop card; the list of Bootables systems has no selection, so the key has no effect there. |

When both `DisableMigrate` and `DisableWriteMedia` are `true`, the app shows
one screen only. That screen tells the user that the organization turned off
the app.

The three forms name the same thing, an image, in both modes:

- The catalog IDs come from the shared catalog,
  [`catalog/catalog.json`](../../catalog/catalog.json). A catalog ID stands for
  the image reference in the `linux` block of that entry.
- A target ID stands for its TunaOS image. `yellowfin:kde:linux/amd64` is
  `ghcr.io/tuna-os/yellowfin:kde`. A target ID of another processor type than
  the computer's counts only for a link or `--target` with that same ID.
- A reference without a tag means the `latest` tag. A reference without a
  registry is on `ghcr.io`.

A sample:

```json
{
  "DisableMigrate": false,
  "DisableWriteMedia": false,
  "AllowedImages": ["bonito-gnome", "ghcr.io/tuna-os/yellowfin:kde"],
  "DefaultImage": "bonito-gnome"
}
```

A value of the wrong type has no effect. For example, the string `"true"` does
not turn off a mode. A non-empty `AllowedImages` array sets a limit even when
none of its entries is usable.

## What a limit on images covers

- The lists of both modes show only the allowed images. When none is left, the
  app says so.
- The write mode shows the desktop cards, not the list of Bootables systems: a
  listing names no image before its check.
- A typed image, a Bootables listing and a request file count only when their
  image is in the list.
- The app does not build a typed image that is in the TunaOS catalog. Select
  it in the list. The entry for your own image is off unless `AllowedImages`
  names an image outside the catalog.
- **Other Image-Based Systems** is hidden. These systems have no image
  reference, so no list can allow them.
- A `cell=` or `digest=` in a link or a request file counts only when it is the
  catalog's own prepared image for an allowed target. A request file must also
  name the image of that target.
- A request file without a `cell` is refused when it pins a digest under
  `resolvedInputs`, or names a `registry` other than `ghcr.io` or
  `relay.tunaos.org`. The app cannot tell that these belong to the allowed
  image. This includes most request files from iso.tunaos.org, which pin
  digests.
- The app checks again when a job or a move starts.

With or without a limit, the app refuses a request file that has a repeated key,
or a key such as `Image` that differs from `image` only in case. The app and its
helper would read such a file differently.

The limit is on the image reference. It does not examine the other contents of
a request file, such as extra packages or commands.

## Ownership and permissions

The file counts only when an administrator alone can change it:

- The file, each folder above it and each symlink on the way are owned by
  root.
- The group and other users cannot write to the file or to those folders.

For example:

```sh
sudo install -d -m 755 -o root -g root /etc/tunaos-media-writer
sudo install -m 644 -o root -g root policy.json /etc/tunaos-media-writer/policy.json
```

All users must be able to read the file, so do not put a secret in it.

## Missing, ignored and unreadable files

| State | Effect |
|---|---|
| No file | No settings. The app works as usual. |
| A file that fails the ownership or permission rules | The app ignores it, as if there were no file. |
| A file that passes the rules but is not a JSON object, or that the app cannot read | Both modes are off. |
| The host cannot say what is there (a folder that the user cannot search, a symlink loop, a command that fails) | Both modes are off. |

## When the app reads the file

The app reads the file one time, when it starts. Until it has the answer, both
choices of the start page are disabled, and links and arguments wait. Quit and open the app again after a
change.

The Flatpak reads the host's file with commands through `flatpak-spawn --host`,
because inside the sandbox the files of root do not show root as their owner.
The tests use fake host commands. A read of a real root-owned file through
`flatpak-spawn --host` is **unproven**.

## Limits

This is a setting of this app, not a security boundary of the computer. A user
who can run other programs can write a USB stick or change the system without
this app.
