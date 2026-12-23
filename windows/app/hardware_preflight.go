package main

import (
	"context"
	"fmt"
	"path/filepath"
)

// The image step of the install starts at imageStepPercent, the download takes
// it to imageCheckPercent, and the next step starts at 5.
const (
	imageStepPercent  = 3.0
	imageCheckPercent = 4.5
)

// preloadAndCheckImageHardware runs before any power-state, disk or boot
// change. Offline-first (docs/branding-and-distribution.md §3): it pulls the
// selected image to C:\wootc\bundle\oci while the user's working Windows
// network still exists, because the deployer initramfs has no Wi-Fi. A
// failed pull is fatal on purpose, so the user sees an error while Windows
// can still show one. It then compares this PC's hardware with the staged
// image. WOOTC_PRELOAD=0 (and an unbranded build) skips the pull; a shipped
// offline bundle for the same image is still checked.
func preloadAndCheckImageHardware(ctx context.Context, imageRef string, signer customImageSigner, emit func(ProgressEvent)) error {
	// A signed custom image (#212): check the signature first, then download
	// only the digest that was checked. The deployer installs only that
	// download, so the download is not optional here.
	pin := ""
	if signer.SignedBy != "" || signer.SignedByKey != "" || signer.KeySHA256 != "" {
		repository, ok := signer.repository()
		if !ok {
			return fmt.Errorf("checking the signature of %s: invalid custom image signer", imageRef)
		}
		message := fmt.Sprintf("Checking that %s signed this image…", repository)
		if signer.SignedByKey != "" {
			message = fmt.Sprintf("Checking that %s's pinned cosign key signed this image…", repository)
		}
		emit(ProgressEvent{
			Step: StepInstallerDownloadingYourLinuxSystem, PhaseID: StepInstallerDownloadingYourLinuxSystem,
			Message: message, Percent: imageStepPercent,
		})
		checked, err := runCustomImageCheck(ctx, imageRef, signer)
		if err != nil {
			return fmt.Errorf("checking the signature of %s: %w", imageRef, err)
		}
		pin = checked.PlatformDigest
		notice := "This image does not come from TunaOS: %s built and signed it."
		if signer.SignedByKey != "" {
			notice = "This image does not come from TunaOS: the key of %s signed it."
		}
		emit(ProgressEvent{
			Step: StepInstallerDownloadingYourLinuxSystem, PhaseID: StepInstallerDownloadingYourLinuxSystem,
			Message: fmt.Sprintf(notice, repository) + " The check does not show that the image is safe or that it starts.", Percent: imageStepPercent,
		})
	}
	if pin == "" && !shouldPreloadImage(effectiveBranding()) {
		if bundle := readBundleInfo(); bundle == nil || bundle.Image != imageRef {
			return nil
		}
	} else if err := stageImageBundle(ctx, imageRef, pin, signer, func(done, total int64) {
		pct := imageStepPercent
		msg := displayStepLabel(StepInstallerDownloadingYourLinuxSystem) + "…"
		if total > 0 {
			pct += (imageCheckPercent - imageStepPercent) * float64(done) / float64(total)
			msg = fmt.Sprintf("%s… %.1f of %.1f GB", displayStepLabel(StepInstallerDownloadingYourLinuxSystem),
				float64(done)/1e9, float64(total)/1e9)
		}
		emit(ProgressEvent{Step: StepInstallerDownloadingYourLinuxSystem, PhaseID: StepInstallerDownloadingYourLinuxSystem, Message: msg, Percent: pct})
	}); err != nil {
		return err
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	emit(ProgressEvent{
		Step: StepInstallerDownloadingYourLinuxSystem, PhaseID: StepInstallerDownloadingYourLinuxSystem,
		Message: "Checking the Linux image for this PC's hardware support…", Percent: imageCheckPercent,
	})
	return enforceHardwareCompatibility(assessStagedHardware(imageRef), StepInstallerDownloadingYourLinuxSystem, imageCheckPercent, emit)
}

// assessStagedHardware compares Windows' active PnP devices with the image
// already downloaded for offline installation. Failure to inventory either
// side is an explicit warning, never a false compatibility pass or refusal.
func assessStagedHardware(imageRef string) HardwareReport {
	target, err := inspectOCIBundle(filepath.Join(bundleDir(), "oci"))
	if err != nil {
		return HardwareReport{Findings: []HardwareFinding{{
			Severity: HardwareWarning,
			Subject:  "hardware compatibility could not be checked",
			Detail:   fmt.Sprintf("%v. Installation may continue, but confirm that the image supports this PC's storage, network and graphics hardware before restarting.", err),
		}}}
	}
	host := readHostHardware()
	report := assessHardware(host, *target)
	report.Findings = append(report.Findings, gpuSteeringFindings(host, imageRef)...)
	return report
}

func enforceHardwareCompatibility(report HardwareReport, step string, percent float64, emit func(ProgressEvent)) error {
	if warnings := report.warningMessages(); len(warnings) > 0 {
		emit(ProgressEvent{
			Step: step, PhaseID: step, Message: "The hardware compatibility check found items to review.",
			Percent: percent, Warnings: warnings,
		})
	}
	return report.blockingError()
}
