package main

import "fmt"

// nativeInstallPlanBinding is what an install intent stays bound to: one
// observed storage volume, by physical identity, and one admitted image.
type nativeInstallPlanBinding struct {
	volume   NativeConfigurationStorage
	imageRef string
}

// bindNativeInstallPlan accepts a plan only for a volume and an image that
// the engine itself observed and admitted. A drive letter the person typed is
// not enough: the volume's disk, partition and NTFS identity are recorded.
func bindNativeInstallPlan(snapshot NativeConfigurationSnapshot, plan InstallConfig) (nativeInstallPlanBinding, error) {
	var binding nativeInstallPlanBinding
	if snapshot.StorageStatus != "observed" {
		return binding, fmt.Errorf("the engine did not observe this computer's storage; read the Linux configuration again")
	}
	matches := 0
	for _, volume := range snapshot.Storage {
		if volume.DriveLetter == plan.StorageDrive {
			binding.volume = volume
			matches++
		}
	}
	if matches != 1 {
		return nativeInstallPlanBinding{}, fmt.Errorf("the chosen storage volume is not one the engine observed")
	}
	if plan.DiskSizeGB < 20 || plan.DiskSizeGB > binding.volume.MaximumRootDiskSizeGB {
		return nativeInstallPlanBinding{}, fmt.Errorf("the chosen volume does not have room for a %d GB Linux disk", plan.DiskSizeGB)
	}
	matches = 0
	var image NativeConfigurationImage
	for _, candidate := range snapshot.Images {
		if candidate.Image.ImageRef == plan.ImageRef {
			image = candidate
			matches++
		}
	}
	if matches != 1 {
		return nativeInstallPlanBinding{}, fmt.Errorf("the chosen image is not in the catalogue the engine observed")
	}
	// An experimental image is bound only for a plan that opted in
	// ("Show untested systems", #313).
	if !image.Admitted && !(image.Experimental && plan.AllowExperimental) {
		return nativeInstallPlanBinding{}, fmt.Errorf("%s", image.AdmissionBlockedReason)
	}
	binding.imageRef = image.Image.ImageRef
	return binding, nil
}

// validateNativePlan is the order of the native plan check (#232):
//
//  1. Validate the plan as requested, with the storage not yet bound
//     (storageUnbound): the checks that depend on where root.disk goes wait.
//  2. Observe the storage. A failure returns the observation's own error.
//  3. Bind the plan to the observed volume and image, and apply what the
//     binding decided (a new-volume offer sets newVolume).
//  4. Validate again, fully, with the observed choice.
//
// The new-volume choice, and with it the "Replace Windows" case of a
// C:-only BitLocker PC, comes only from the observation, never from the
// request. Nightly 49492576042 refused that case in step 1 of the old
// order, which validated once before binding; 49514805141 lost the plan
// check when the storage read ran first, before validation.
func validateNativePlan(plan InstallConfig, validate func(InstallConfig) (InstallConfig, error),
	observe func() (NativeConfigurationSnapshot, error)) (InstallConfig, nativeInstallPlanBinding, error) {
	plan.newVolume = false
	plan.storageUnbound = true
	first, err := validate(plan)
	if err != nil {
		return InstallConfig{}, nativeInstallPlanBinding{}, err
	}
	snapshot, err := observe()
	if err != nil {
		return InstallConfig{}, nativeInstallPlanBinding{}, fmt.Errorf("the engine could not observe this computer's storage: %w", err)
	}
	first.storageUnbound = false
	binding, err := bindNativeInstallPlan(snapshot, first)
	if err != nil {
		return InstallConfig{}, nativeInstallPlanBinding{}, err
	}
	second, err := validate(binding.apply(first))
	if err != nil {
		return InstallConfig{}, nativeInstallPlanBinding{}, err
	}
	if second.storageUnbound || second.newVolume != binding.volume.NewVolume {
		return InstallConfig{}, nativeInstallPlanBinding{}, fmt.Errorf("the plan check lost the observed storage choice")
	}
	return second, binding, nil
}

// apply carries what the binding decided into the validated plan: an offer of
// a new volume (NativeConfigurationStorage.NewVolume) makes the install create
// that volume first. A request cannot set it.
func (binding nativeInstallPlanBinding) apply(cfg InstallConfig) InstallConfig {
	cfg.newVolume = binding.volume.NewVolume
	return cfg
}

// unchangedIn re-binds the plan against a new observation and requires the
// same physical volume. A swapped disk or a reformatted volume refuses.
func (binding nativeInstallPlanBinding) unchangedIn(snapshot NativeConfigurationSnapshot, plan InstallConfig) error {
	current, err := bindNativeInstallPlan(snapshot, plan)
	if err != nil {
		return err
	}
	if current.volume.ID != binding.volume.ID || current.volume.DiskGUID != binding.volume.DiskGUID ||
		current.volume.PartitionGUID != binding.volume.PartitionGUID || current.volume.NtfsSerial != binding.volume.NtfsSerial ||
		current.volume.NewVolume != binding.volume.NewVolume || current.imageRef != binding.imageRef {
		return fmt.Errorf("the chosen storage volume changed since the plan was checked")
	}
	return nil
}
