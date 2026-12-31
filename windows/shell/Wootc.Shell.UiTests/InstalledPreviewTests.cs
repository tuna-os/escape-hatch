using System.Diagnostics;
using System.Security.Cryptography;
using System.Text.Json;
using FlaUI.Core;
using FlaUI.Core.AutomationElements;
using FlaUI.UIA3;
using Xunit;

namespace Wootc.Shell.UiTests;

public sealed class InstalledPreviewTests
{
    [Fact]
    public async Task ActualInstalledPreviewBrandAndAuthenticatedStartup()
    {
        string executable = Environment.GetEnvironmentVariable("WOOTC_NATIVE_INSTALLED_EXE")
            ?? throw new InvalidOperationException("Actual installed preview path required");
        string brandSource = Environment.GetEnvironmentVariable("WOOTC_NATIVE_BRAND_SOURCE")
            ?? throw new InvalidOperationException("Selected immutable source brand required");
        using var brand = JsonDocument.Parse(File.ReadAllBytes(brandSource));
        string product = brand.RootElement.GetProperty("productName").GetString()!;
        string distribution = brand.RootElement.GetProperty("name").GetString()!;
        // A brand without a catalog of its own is vendor-neutral: its header
        // names the picked system and wears no distribution's mark or colours.
        bool neutral = !brand.RootElement.TryGetProperty("catalog", out var catalog) || catalog.GetArrayLength() == 0;
        Assert.True(File.Exists(Path.Combine(Path.GetDirectoryName(executable)!, "native-package.json")));
        Assert.StartsWith(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles) + Path.DirectorySeparatorChar, executable, StringComparison.OrdinalIgnoreCase);
        using var automation = new UIA3Automation();
        var launch = new ProcessStartInfo(executable) { UseShellExecute = false, WorkingDirectory = Path.GetDirectoryName(executable)! };
        launch.Environment["WOOTC_NATIVE_PREVIEW_INPUT_OBSERVATION"]="1";
        using var process = Process.Start(launch)
            ?? throw new InvalidOperationException("Installed shell did not start");
        _ = process.Handle;
        using var application = Application.Attach(process.Id);
        try
        {
            var window = application.GetMainWindow(automation, TimeSpan.FromSeconds(30));
            Assert.NotNull(window);
            AutomationElement Find(string id) => window.FindFirstDescendant(cf => cf.ByAutomationId(id)) ?? throw new InvalidOperationException($"Installed preview element {id} absent");
            Assert.Equal(product, window.Title);
            Assert.Equal(product, Find("ProductName").Name);
            if (neutral) Assert.False(string.IsNullOrWhiteSpace(Find("DistributionName").Name));
            else Assert.Equal(distribution, Find("DistributionName").Name);
            Assert.Contains("changes nothing until you confirm", Find("PreviewStatus").Name);
            // Native brand assets come from the same source brand directory.
            var root = brand.RootElement;
            bool palette = root.TryGetProperty("accent", out _) || root.TryGetProperty("background", out _);
            Assert.Equal(palette && !neutral ? "Palette: brand" : "Palette: system", Find("ProductName").Properties.HelpText.ValueOrDefault);
            string sourceLogo = Path.Combine(Path.GetDirectoryName(brandSource)!, "logo.svg");
            string installedLogo = Path.Combine(Path.GetDirectoryName(executable)!, "Branding", "logo.svg");
            Assert.Equal(File.Exists(sourceLogo), File.Exists(installedLogo));
            if (neutral)
            {
                Assert.Null(window.FindFirstDescendant(cf => cf.ByAutomationId("BrandLogo")));
                Assert.Null(window.FindFirstDescendant(cf => cf.ByAutomationId("BrandEmoji")));
            }
            else if (File.Exists(sourceLogo))
            {
                Assert.Equal(Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(sourceLogo))), Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(installedLogo))));
                var logo = Find("BrandLogo");
                Assert.Equal(distribution + " logo", logo.Name);
                using var logoDeadline = new CancellationTokenSource(TimeSpan.FromSeconds(20));
                while (logo.Properties.HelpText.ValueOrDefault != "Brand logo loaded")
                {
                    if (logoDeadline.IsCancellationRequested) throw new InvalidOperationException($"Brand logo did not load: {logo.Properties.HelpText.ValueOrDefault}");
                    await Task.Delay(100);
                }
                Assert.True(logo.BoundingRectangle.Height > 0);
                Assert.Null(window.FindFirstDescendant(cf => cf.ByAutomationId("BrandEmoji")));
            }
            else
            {
                Assert.Null(window.FindFirstDescendant(cf => cf.ByAutomationId("BrandLogo")));
                string emoji = root.TryGetProperty("logoEmoji", out var mark) ? mark.GetString() ?? "" : "";
                if (emoji.Length != 0) Assert.Equal(emoji, Find("BrandEmoji").Name);
            }
            // The startup read and the read of the list of systems start by
            // themselves when the window shows.
            await DetailsArea.OpenAsync(window);
            async Task Expect(string id, string expected)
            {
                using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(45));
                while (Find(id).Name != expected)
                {
                    if (deadline.IsCancellationRequested) throw new InvalidOperationException($"Expected installed {id}={expected}; observed {Find(id).Name}; {Find("ConnectionStatus").Name}; {Find("ConnectionStatus").Properties.HelpText.Value}; disconnectEnabled={Find("DisconnectEngine").IsEnabled}; disconnectOffscreen={Find("DisconnectEngine").IsOffscreen}");
                    await Task.Delay(100);
                }
            }
            await Expect("ConnectionStatus", "Ready");
            await Expect("StartupRoute", "Review your computer before installation");
            await Expect("StartupObservations", "Running: False; Existing: False; Lifecycle: ; Recovery: ; Install: none");
            Assert.Null(window.FindFirstDescendant(cf => cf.ByAutomationId("StartInstall")));
            using (var configurationDeadline = new CancellationTokenSource(TimeSpan.FromSeconds(60)))
            {
                AutomationElement? configurationObservation=null;
                while (true)
                {
                    configurationObservation=window.FindFirstDescendant(cf=>cf.ByAutomationId("ConfigurationObservation"));
                    if (configurationObservation?.Name.Contains("installation authorization: unavailable") == true) break;
                    if (configurationDeadline.IsCancellationRequested) throw new InvalidOperationException($"Actual configuration RPC/view unavailable; {Find("StartupObservations").Name}; {Find("ConnectionStatus").Properties.HelpText.Value}; disconnectEnabled={Find("DisconnectEngine").IsEnabled}; disconnectOffscreen={Find("DisconnectEngine").IsOffscreen}");
                    await Task.Delay(100);
                }
                Assert.NotNull(configurationObservation);
            }
            using (var firstCompletion = new CancellationTokenSource(TimeSpan.FromSeconds(5)))
            {
                while(!Find("ReadConfiguration").Properties.HelpText.Value.EndsWith("; State:completed",StringComparison.Ordinal))
                {if(firstCompletion.IsCancellationRequested)throw new InvalidOperationException("First configuration view appeared without completed consumer");await Task.Delay(50);}
            }
            string initialGeneration=Find("ReadConfiguration").Properties.HelpText.Value;
            // The window counts its configuration reads and never resets the
            // count, not even for a new engine: no two reads share a number.
            const string generationPrefix="ConfigurationGeneration:";
            long Generation(string read)
            {
                Assert.StartsWith(generationPrefix,read);
                return long.Parse(read[generationPrefix.Length..].Split(';')[0],System.Globalization.CultureInfo.InvariantCulture);
            }
            async Task TypePublicPassword(string id)
            {
                const string publicPassword="public component fixture password";
                var field=Find(id);field.Focus();
                Assert.True(field.Properties.HasKeyboardFocus.Value,$"Public {id} typing refused: keyboard focus not observed");
                string previous=field.Properties.HelpText.Value;
                int prior=string.IsNullOrEmpty(previous)?0:int.Parse(previous["InputChangeSequence:".Length..],System.Globalization.CultureInfo.InvariantCulture);
                FlaUI.Core.Input.Keyboard.Type(publicPassword);
                using var inputDeadline=new CancellationTokenSource(TimeSpan.FromSeconds(5));
                while(field.Properties.HelpText.Value!=$"InputChangeSequence:{prior+publicPassword.Length}")
                {if(inputDeadline.IsCancellationRequested)throw new InvalidOperationException($"Public {id} input consumption not observed; {field.Properties.HelpText.Value}; focus={field.Properties.HasKeyboardFocus.Value}; read={Find("ReadConfiguration").Properties.HelpText.Value}");await Task.Delay(50);}
                Assert.True(field.Properties.HasKeyboardFocus.Value,$"Public {id} input receipt arrived without retained keyboard focus");
                Assert.Equal(initialGeneration,Find("ReadConfiguration").Properties.HelpText.Value);
            }
            // A TextBlock's text; "" for an empty one, which has no Name in WinUI.
            string Text(string id)=>DetailsArea.Text(window,id);
            // A page appears after the click that opens it is handled.
            async Task<AutomationElement> Shown(string id)
            {
                using var deadline=new CancellationTokenSource(TimeSpan.FromSeconds(10));
                while(true)
                {
                    var element=window.FindFirstDescendant(cf=>cf.ByAutomationId(id));
                    if(element is not null)return element;
                    if(deadline.IsCancellationRequested)throw new InvalidOperationException($"Installed preview element {id} did not appear");
                    await Task.Delay(100);
                }
            }
            // Selects one system and waits for the page's answer: Next, or the engine's reason.
            async Task<bool> Offered(int index)
            {
                (await Shown("ImageChoice")).AsListBox().Select(index);
                using var deadline=new CancellationTokenSource(TimeSpan.FromSeconds(5));
                while(!deadline.IsCancellationRequested)
                {
                    if(Find("SystemNext").IsEnabled)return true;
                    string problem=Text("SystemProblem");
                    if(problem.Length!=0&&problem!="Choose a system.")return false;
                    await Task.Delay(100);
                }
                return Find("SystemNext").IsEnabled;
            }
            // The mode page: moving this PC is selected at start.
            Find("ModeNext").AsButton().Invoke();
            await Shown("SystemNext");
            // Step 1: no system is chosen at start.
            Assert.False(Find("SystemNext").IsEnabled);
            Assert.Equal("Choose a system.",Text("SystemProblem"));
            int imageCount=Find("ImageChoice").AsListBox().Items.Length;
            Assert.True(imageCount>0,"The list of systems is empty");
            // An image the engine does not admit keeps Next disabled; try the next one.
            int image=0;
            bool offeredImage=await Offered(image);
            Assert.Contains("content verified: False",Text("ImageFacts"));
            while(!offeredImage&&++image<imageCount)offeredImage=await Offered(image);
            if(!offeredImage)throw new InvalidOperationException($"No observed image is offered: {Text("SystemProblem")}");
            Find("SystemNext").AsButton().Invoke();
            // Step 2: the apps.
            (await Shown("AppsNext")).AsButton().Invoke();
            // Step 3: the account and the disk.
            (await Shown("LinuxUsername")).AsTextBox().Text="fixture_user";
            await TypePublicPassword("LinuxPassword");
            await TypePublicPassword("LinuxPasswordConfirmation");
            var selectedEncryption=Find("LinuxEncryption").AsComboBox().SelectedItem;
            Assert.NotNull(selectedEncryption);
            Assert.Equal("No encryption",selectedEncryption.Text);
            // A separate install-purpose session of the same engine process
            // checks this plan (original-user capture, the plan over its own
            // pipe) when Next is chosen. The test never confirms an accepted intent, so it cannot install.
            // The engine's default size can exceed what a hosted volume holds.
            // Every observed volume holds at least 20 GB, the form's minimum.
            var diskSize=Find("LinuxDiskSize");
            void SetDiskSize(int gb)
            {
                if(diskSize.Patterns.RangeValue.IsSupported){diskSize.Patterns.RangeValue.Pattern.SetValue(gb);return;}
                var sizeText=diskSize.FindFirstDescendant(cf=>cf.ByControlType(FlaUI.Core.Definitions.ControlType.Edit))?.AsTextBox()??throw new InvalidOperationException("Disk size input is absent");
                sizeText.Text=gb.ToString(System.Globalization.CultureInfo.InvariantCulture);sizeText.Focus();FlaUI.Core.Input.Keyboard.Type(FlaUI.Core.WindowsAPI.VirtualKeyShort.TAB);
            }
            SetDiskSize(20);
            // An image with a minimum Linux disk (catalog minDiskGiB, e.g. 40 GB
            // for Bazzite) refuses 20 GB with "needs a Linux disk of at least N GB".
            // Raise the size to that minimum; if the drive cannot hold it, the
            // form's space refusal below is the honest outcome.
            var minimumDisk=new System.Text.RegularExpressions.Regex("needs a Linux disk of at least (\\d+) GB");
            var storageChoice=Find("StorageChoice").AsComboBox();
            storageChoice.Expand();int volumes=storageChoice.Items.Length;
            // The engine's eligible volumes (GPT basic data, NTFS, fixed, unencrypted),
            // with each drive's real free space, for the log of this run.
            string observedVolumes=string.Join(", ",storageChoice.Items.Select(item=>{string letter=item.Text[..1];try{return $"{letter}: {new DriveInfo(letter).AvailableFreeSpace>>30} GB free";}catch(ArgumentException){return letter;}}));
            storageChoice.Collapse();
            Console.WriteLine($"Observed storage volumes: {observedVolumes}");
            Assert.True(volumes>0,"No observed storage volume");
            // Between several drives the person picks, so the form is not yet
            // complete. A single drive is preselected: a runner whose C: holds
            // less than 20 GB offers only D:.
            if(volumes>1)Assert.False(Find("PrepareInstall").IsEnabled);
            // Try each offered image on each volume until the form makes a plan.
            // A new image means Back to step 1, then Next again.
            int lastOffered=image;
            while(true)
            {
                storageChoice=Find("StorageChoice").AsComboBox();
                for(int volume=0;volume<volumes&&!Find("PrepareInstall").IsEnabled;volume++)
                {
                    storageChoice.Expand();storageChoice.Select(volume);storageChoice.Collapse();
                    // Start each image and volume at the smallest disk: a size
                    // raised to an earlier image's minimum stays raised, and is
                    // then refused only as too large for this volume (wootc
                    // brand, dispatch 50070988505: 40 GB on a C: with 24 GB free).
                    SetDiskSize(20);
                    // The engine may read the image's size from its registry
                    // (GetNativeInstallSpace, up to 30 s) before the form can judge the plan.
                    using(var answered=new CancellationTokenSource(TimeSpan.FromSeconds(35)))
                        while(Text("InstallBlockedReason").StartsWith("Checking how much working space",StringComparison.Ordinal)&&!answered.IsCancellationRequested)await Task.Delay(100);
                    var minimum=minimumDisk.Match(Text("InstallBlockedReason"));
                    if(minimum.Success)
                    {
                        SetDiskSize(int.Parse(minimum.Groups[1].Value,System.Globalization.CultureInfo.InvariantCulture));
                        using var recheck=new CancellationTokenSource(TimeSpan.FromSeconds(35));
                        while(Text("InstallBlockedReason").StartsWith("Checking how much working space",StringComparison.Ordinal)&&!recheck.IsCancellationRequested)await Task.Delay(100);
                    }
                    using var offered=new CancellationTokenSource(TimeSpan.FromSeconds(2));
                    while(!Find("PrepareInstall").IsEnabled&&!offered.IsCancellationRequested)await Task.Delay(50);
                }
                if(Find("PrepareInstall").IsEnabled||image+1>=imageCount)break;
                Find("AccountBack").AsButton().Invoke();
                (await Shown("AppsBack")).AsButton().Invoke();
                bool next=false;
                while(!next&&++image<imageCount)next=await Offered(image);
                // No other offered image: step 3 again with the last one, for its refusal below.
                if(!next)await Offered(lastOffered);
                else lastOffered=image;
                Find("SystemNext").AsButton().Invoke();
                (await Shown("AppsNext")).AsButton().Invoke();
                await Shown("StorageChoice");
                if(!next)break;
            }
            var prepareInstall=Find("PrepareInstall").AsButton();
            // The form keeps the image's working space (GetNativeInstallSpace)
            // free beside the Linux disk, as the Wails launchpad does. A runner
            // whose drives cannot hold the smallest disk beside it gets no plan
            // from any image (C: had 28 GB free in run 38908347372). Then the
            // refusal must be the form's space refusal, stated against the
            // drive's actual free space; there is no honest plan to check.
            bool planReachable=prepareInstall.IsEnabled;
            if(!planReachable)
            {
                string blocked=Text("InstallBlockedReason");
                // Two refusals are honest here: no 20 GB disk fits, or the
                // image's minimum Linux disk (catalog minDiskGiB, 40 GB for
                // Bazzite) does not fit beside the working space (scheduled
                // run 50040009733: C: had 23 GB free).
                const string kept="(?:about (\\d+) GB of working space to unpack .+ during the install \\(given back when it finishes\\)|the 15 GB Windows needs to keep working)";
                var space=System.Text.RegularExpressions.Regex.Match(blocked,
                    "^([A-Z]): has (\\d+) GB free, and "+kept+" has to stay free beside the Linux disk\\. Free up space first\\.$");
                var minimumSpace=System.Text.RegularExpressions.Regex.Match(blocked,
                    "^([A-Z]): has (\\d+) GB free\\. .+ needs a Linux disk of at least (\\d+) GB, and "+kept+" has to stay free beside it\\. Free up at least (\\d+) GB on \\1:, then try again\\.$");
                if(!space.Success&&!minimumSpace.Success)throw new InvalidOperationException($"No observed image and volume made a complete plan; {blocked}; size={(diskSize.Patterns.RangeValue.IsSupported?diskSize.Patterns.RangeValue.Pattern.Value.Value:double.NaN)}");
                var refusal=space.Success?space:minimumSpace;
                long Number(int group)=>long.Parse(refusal.Groups[group].Value,System.Globalization.CultureInfo.InvariantCulture);
                long statedFree=Number(2);
                int keptGroup=space.Success?3:4;
                long keptGb=refusal.Groups[keptGroup].Success?Math.Max(15,Number(keptGroup)):15;
                long smallestDisk=space.Success?20:Number(3);
                long actualFree=new DriveInfo(refusal.Groups[1].Value).AvailableFreeSpace>>30;
                Assert.True(Math.Abs(actualFree-statedFree)<=2,$"The form's free space ({statedFree} GB) is not the drive's ({actualFree} GB)");
                Assert.True(statedFree-keptGb<smallestDisk,$"The form refused a drive that holds a {smallestDisk} GB disk beside {keptGb} GB: {blocked}");
                if(minimumSpace.Success)
                    Assert.True(Number(5)>=smallestDisk-(statedFree-keptGb),$"The form asks to free too little for a {smallestDisk} GB disk: {blocked}");
                Console.WriteLine($"Install plan check unreachable on this runner: {blocked} (observed volumes: {observedVolumes})");
            }
            if(planReachable)
            {
            Assert.Null(window.FindFirstDescendant(cf=>cf.ByAutomationId("InstallLinux")));
            string stateRoot=Path.Combine(Path.GetPathRoot(Environment.SystemDirectory)!,"wootc");
            bool stateRootBefore=Directory.Exists(stateRoot);
            prepareInstall.Invoke();
            string gateStatus="";
            using(var refusalDeadline=new CancellationTokenSource(TimeSpan.FromSeconds(150)))
            {
                while((gateStatus=Text("InstallGateStatus")).Length==0||gateStatus.StartsWith("Checking this plan with the engine",StringComparison.Ordinal))
                {
                    if(refusalDeadline.IsCancellationRequested)throw new InvalidOperationException($"Install plan check did not finish; {Find("ConnectionStatus").Properties.HelpText.Value}");
                    await Task.Delay(100);
                }
            }
            bool accepted=gateStatus.Contains("accepted this plan",StringComparison.Ordinal);
            Assert.True(accepted||new[]{"Secure Boot","BitLocker","tested set"}.Any(text=>gateStatus.Contains(text,StringComparison.Ordinal)),
                $"The plan did not reach the engine's own validation: {gateStatus}");
            Assert.Equal(accepted,Find("InstallLinux").IsEnabled);
            // Back to step 3: the plan can be checked again.
            Find("ReviewBack").AsButton().Invoke();
            Assert.True((await Shown("PrepareInstall")).IsEnabled);
            Assert.Null(window.FindFirstDescendant(cf=>cf.ByAutomationId("InstallConfirmation")));
            Assert.Equal(stateRootBefore,Directory.Exists(stateRoot));
            Console.WriteLine($"Install plan check outcome: {gateStatus}");
            // The plan check used the engine's one install session, and the
            // process ends with it (ADR 0006, decision 2). Connect again: the
            // new engine reads the startup status and the configuration.
            long sharedGeneration=Generation(Find("ReadConfiguration").Properties.HelpText.Value);
            Find("DisconnectEngine").AsButton().Invoke();
            await Expect("ConnectionStatus","Offline");
            Find("ConnectEngine").AsButton().Invoke();
            await Expect("ConnectionStatus","Ready");
            using(var reconnected=new CancellationTokenSource(TimeSpan.FromSeconds(60)))
            {
                string read;
                while(Generation(read=Find("ReadConfiguration").Properties.HelpText.Value)<=sharedGeneration||!read.EndsWith("; State:completed",StringComparison.Ordinal))
                {
                    if(reconnected.IsCancellationRequested)throw new InvalidOperationException($"No configuration from the new engine; {read}; {Find("ConnectionStatus").Name}; {Find("ConnectionStatus").Properties.HelpText.Value}");
                    await Task.Delay(100);
                }
                // A failed read completes too, with its reason in this text.
                Assert.Contains("installation authorization: unavailable",Text("ConfigurationObservation"));
            }
            }
            // Drive a real second configuration RPC, then disconnect while its
            // consumer is pending. A late response must not restore the form.
            var secondRead=Find("ReadConfiguration").AsButton();
            string beforeFocus=secondRead.Properties.HelpText.Value;
            secondRead.Focus();
            Assert.Equal(beforeFocus,secondRead.Properties.HelpText.Value);
            using(var visibleDeadline=new CancellationTokenSource(TimeSpan.FromSeconds(5)))
            {
                while(secondRead.IsOffscreen)
                {
                    if(visibleDeadline.IsCancellationRequested)throw new InvalidOperationException($"Focused configuration action remained offscreen; bounds={secondRead.BoundingRectangle}; focus={secondRead.Properties.HasKeyboardFocus.Value}");
                    await Task.Delay(50);
                }
            }
            Assert.True(secondRead.Properties.HasKeyboardFocus.Value);
            Assert.False(secondRead.IsOffscreen);
            using (var completionDeadline = new CancellationTokenSource(TimeSpan.FromSeconds(5)))
            {
                while (!secondRead.IsEnabled || !secondRead.Properties.HelpText.Value.EndsWith("; State:completed", StringComparison.Ordinal))
                {
                    if (completionDeadline.IsCancellationRequested) throw new InvalidOperationException($"First configuration consumer did not complete; {secondRead.Properties.HelpText.Value}; enabled={secondRead.IsEnabled}");
                    await Task.Delay(50);
                }
            }
            string completedRead = secondRead.Properties.HelpText.Value;
            long completedGeneration = Generation(completedRead);
            long completedRequest = long.Parse(completedRead.Split(';')[1].Trim()["Request:".Length..], System.Globalization.CultureInfo.InvariantCulture);
            Assert.True(completedRequest > 0);
            bool CurrentRequestPending()
            {
                string observed = secondRead.Properties.HelpText.Value;
                string prefix=$"ConfigurationGeneration:{completedGeneration + 1}; Request:";
                return observed.StartsWith(prefix, StringComparison.Ordinal) && observed.EndsWith("; State:pending", StringComparison.Ordinal) && long.TryParse(observed[prefix.Length..].Split(';')[0], out long request) && request > completedRequest;
            }
            Assert.True(secondRead.IsEnabled);
            try { secondRead.Invoke(); }
            catch (Exception) { throw new InvalidOperationException($"Second read UI dispatch refused; before={completedRead}; after={secondRead.Properties.HelpText.Value}; enabled={secondRead.IsEnabled}"); }
            using (var pendingDeadline = new CancellationTokenSource(TimeSpan.FromSeconds(5)))
            {
                while (secondRead.IsEnabled || !CurrentRequestPending())
                {
                    if (pendingDeadline.IsCancellationRequested) throw new InvalidOperationException("Actual second configuration read did not start");
                    await Task.Delay(50);
                }
            }
            // The disconnect action lives in the Details area: it must still be open.
            var detailsState=DetailsArea.State(window);
            Assert.True(detailsState==FlaUI.Core.Definitions.ExpandCollapseState.Expanded,$"The Details area is {detailsState}, not Expanded, before the disconnect action is checked");
            var disconnect=Find("DisconnectEngine").AsButton();
            disconnect.Focus();
            disconnect.Patterns.ScrollItem.PatternOrDefault?.ScrollIntoView();
            using(var disconnectDeadline=new CancellationTokenSource(TimeSpan.FromSeconds(5)))
            {
                while(disconnect.IsOffscreen)
                {
                    if(disconnectDeadline.IsCancellationRequested)throw new InvalidOperationException($"Focused disconnect action remained offscreen; bounds={disconnect.BoundingRectangle}; focus={disconnect.Properties.HasKeyboardFocus.Value}; details={DetailsArea.State(window)}; read={Find("ReadConfiguration").Properties.HelpText.Value}");
                    await Task.Delay(50);
                }
            }
            Assert.True(disconnect.IsEnabled);
            Assert.False(disconnect.IsOffscreen);
            disconnect.Invoke();
            await Expect("ConnectionStatus", "Offline");
            Assert.True(Find("DisconnectEngine").Properties.HelpText.Value == "ConfigurationReadPending:True", "Second configuration read completed before disconnect; overlap was not observed");
            Assert.False(Find("ReadConfiguration").IsEnabled);
            Assert.Null(window.FindFirstDescendant(cf=>cf.ByAutomationId("ConfigurationObservation")));
            window.Close();
            using var closeDeadline = new CancellationTokenSource(TimeSpan.FromSeconds(10));
            await process.WaitForExitAsync(closeDeadline.Token);
            Assert.Equal(0, process.ExitCode);
        }
        finally
        {
            if (!process.HasExited) { process.CloseMainWindow(); if (!process.WaitForExit(5000)) { process.Kill(); process.WaitForExit(5000); } }
        }
    }
}
