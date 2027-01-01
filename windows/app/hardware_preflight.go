package main

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"time"
)

// The image step of the install starts at imageStepPercent, the download takes
// it to imageCheckPercent, and the next step starts at 5.
const (
	imageStepPercent  = 3.0
	imageCheckPercent = 4.5
)

// preloadAndCheckImage runs before any power-state, disk or boot
// change. Offline-first (docs/branding-and-distribution.md §3): it pulls the
// selected image to C:\wootc\bundle\oci while the user's working Windows
// network still exists, because the deployer initramfs has no Wi-Fi. A
// failed pull is fatal on purpose, so the user sees an error while Windows
// can still show one. It then compares this PC's hardware with the staged
// image, and the room on the ESP with the image's startup files (#715).
// WOOTC_PRELOAD=0 (and an unbranded build) skips the pull of an image that
// needs no signature check; a shipped offline bundle for the same image is
// still inspected. It sets cfg.requireBundle for an image that the deployer
// must not download again.
func preloadAndCheckImage(ctx context.Context, cfg *InstallConfig, emit func(ProgressEvent)) error {
	imageRef, signer := cfg.ImageRef, cfg.customImageSigner()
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
	} else if imageShippedAt(bundleDir(), imageRef) {
		// An offline installer brought the image and must work without a
		// network. Whoever made the installer chose these bytes.
		cfg.requireBundle = true
	} else if listed, err := listedInstallerImage(imageRef); err != nil {
		return err
	} else if listed != nil {
		// An image of the installer's own catalog (#939), also when a policy
		// or --managed chose it.
		emit(ProgressEvent{
			Step: StepInstallerDownloadingYourLinuxSystem, PhaseID: StepInstallerDownloadingYourLinuxSystem,
			Message: fmt.Sprintf("Checking who signed %s…", listed.Name), Percent: imageStepPercent,
		})
		checked, by, err := runCatalogImageCheck(ctx, *listed)
		if err != nil {
			return err
		}
		pin, signer, cfg.requireBundle = checked.PlatformDigest, by, true
		repository, _ := by.repository()
		emit(ProgressEvent{
			Step: StepInstallerDownloadingYourLinuxSystem, PhaseID: StepInstallerDownloadingYourLinuxSystem,
			Message: fmt.Sprintf("%s signed this copy of %s.", repository, listed.Name), Percent: imageStepPercent,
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
	target, inspectErr := inspectOCIBundle(filepath.Join(bundleDir(), "oci"))
	if err := enforceHardwareCompatibility(assessStagedHardware(*cfg, target, inspectErr), StepInstallerDownloadingYourLinuxSystem, imageCheckPercent, emit); err != nil {
		return err
	}
	if target == nil {
		return nil // the hardware report just warned that the image is not readable
	}
	warning, err := checkPhase2ESPSpace(*cfg, target)
	if err != nil {
		return err
	}
	if warning != "" {
		emit(ProgressEvent{
			Step: StepInstallerDownloadingYourLinuxSystem, PhaseID: StepInstallerDownloadingYourLinuxSystem,
			Message: "The size of the startup files could not be checked.", Percent: imageCheckPercent, Warnings: []string{warning},
		})
	}
	return nil
}

// assessStagedHardware compares Windows' active PnP devices with the image
// already downloaded for offline installation. Failure to inventory either
// side is an explicit warning, never a false compatibility pass or refusal.
func assessStagedHardware(cfg InstallConfig, target *TargetKernel, err error) HardwareReport {
	if err != nil {
		return HardwareReport{Findings: []HardwareFinding{{
			Severity: HardwareWarning,
			Subject:  "hardware compatibility could not be checked",
			Detail:   fmt.Sprintf("%v. Installation may continue, but confirm that the image supports this PC's storage, network and graphics hardware before restarting.", err),
		}}}
	}
	host := readHostHardware()
	report := assessHardware(host, *target)
	report.Findings = append(report.Findings, gpuSteeringFindings(host, cfg.ImageRef, plansOwnKernel(cfg))...)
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

// graphicsReadLimit bounds the device read of graphicsWarnings, which runs
// inside the shell's deadline for the plan check. Its time on Windows is not
// measured.
const graphicsReadLimit = 10 * time.Second

// graphicsWarnings is the GPU part of the staged hardware report for the
// install grant, which the review page shows before the install starts (#717).
// It needs no image. The result is a list, empty when there is no warning. It
// reads the devices only for an image with a GPU rule, and it does not wait
// longer than limit or ctx for them: a read that does not give the whole list
// is a warning, never a refusal or a silent pass.
func graphicsWarnings(ctx context.Context, cfg InstallConfig, readHost func(context.Context) HostHardware, secureBootOn, secureBootKnown bool, limit time.Duration) []string {
	if !hasGPURule(cfg.ImageRef) {
		return []string{}
	}
	readCtx, cancel := context.WithTimeout(ctx, limit)
	defer cancel()
	result := make(chan HostHardware, 1)
	go func() { result <- readHost(readCtx) }()
	var host HostHardware
	select {
	case host = <-result:
	case <-readCtx.Done():
		host.IncompleteWhy = fmt.Sprintf("the device list was not read in time: %v", readCtx.Err())
	}
	ownKernel := isComposefsNvidiaImage(cfg.ImageRef) && startsOwnKernel(cfg.Bootloader, secureBootOn, secureBootKnown)
	findings := gpuSteeringFindings(host, cfg.ImageRef, ownKernel)
	if !host.Complete && len(findings) == 0 {
		// The engine log keeps the cause.
		fmt.Fprintf(os.Stderr, "native-install: graphics card not checked: %s\n", host.IncompleteWhy)
		findings = []HardwareFinding{{Severity: HardwareWarning, Subject: "graphics card not checked",
			Detail: "Windows did not give the list of devices. Confirm that the image supports this PC's graphics card before you install."}}
	}
	return append([]string{}, HardwareReport{Findings: findings}.warningMessages()...)
}

// plansOwnKernel applies startsOwnKernel to this install. It asks for the
// Secure Boot state, which costs a PowerShell start, only for the images whose
// warning depends on it.
func plansOwnKernel(cfg InstallConfig) bool {
	if !isComposefsNvidiaImage(cfg.ImageRef) {
		return false
	}
	on, known := secureBootState()
	return startsOwnKernel(cfg.Bootloader, on, known)
}
