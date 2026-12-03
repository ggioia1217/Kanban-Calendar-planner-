# Tech Inventory - Windows spec collector
# Collects this computer's hardware details and sends them to the inventory server.
# Run:  powershell -ExecutionPolicy Bypass -File collect_specs.ps1
# Optional: -Category Laptop|Desktop   -Server http://...   -DryRun (just print, don't send)
param(
  [string]$Server = "__SERVER__",
  [string]$Token = "__TOKEN__",
  [string]$Category = "",
  [switch]$DryRun
)
$ErrorActionPreference = "Stop"

$cs   = Get-CimInstance Win32_ComputerSystem
$bios = Get-CimInstance Win32_BIOS
$os   = Get-CimInstance Win32_OperatingSystem
$cpu  = Get-CimInstance Win32_Processor | Select-Object -First 1
$enc  = Get-CimInstance Win32_SystemEnclosure | Select-Object -First 1
$prod = Get-CimInstance Win32_ComputerSystemProduct

# Laptop chassis types: 8-14, 30-32
if (-not $Category) {
  $laptopTypes = 8,9,10,11,12,14,30,31,32
  $Category = if ($enc.ChassisTypes | Where-Object { $laptopTypes -contains $_ }) { "Laptop" } else { "Desktop" }
}

$ramGB = [math]::Round(($cs.TotalPhysicalMemory / 1GB))
$disks = @()
try {
  # Get-PhysicalDisk knows SSD vs HDD (Windows 8 / Server 2012 and later)
  $disks = Get-PhysicalDisk -ErrorAction Stop | Where-Object { $_.BusType -ne "USB" } | ForEach-Object {
    "{0} GB {1} ({2})" -f [math]::Round($_.Size / 1GB), $_.MediaType, $_.FriendlyName.Trim()
  }
} catch {}
if (-not $disks) {
  $disks = Get-CimInstance Win32_DiskDrive | Where-Object { $_.InterfaceType -ne "USB" } | ForEach-Object {
    "{0} GB ({1})" -f [math]::Round($_.Size / 1GB), $_.Model.Trim()
  }
}
$gpu = (Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name) -join "; "
$mac = (Get-CimInstance Win32_NetworkAdapterConfiguration | Where-Object { $_.IPEnabled -and $_.MACAddress } |
        Select-Object -ExpandProperty MACAddress) -join ", "

$make = $cs.Manufacturer
$model = $cs.Model
if ($make -match "Lenovo" -and $prod.Version) { $model = "$($prod.Version) ($($cs.Model))" }  # Lenovo keeps the friendly name here

$data = [ordered]@{
  computer_name = $env:COMPUTERNAME
  category      = $Category
  make          = $make
  model         = $model
  serial        = $bios.SerialNumber.Trim()
  cpu           = $cpu.Name.Trim()
  ram           = "$ramGB GB"
  storage       = ($disks -join "; ")
  os            = "$($os.Caption) $($os.Version) (build $($os.BuildNumber))"
  graphics      = $gpu
  mac_address   = $mac
  current_user  = $cs.UserName
}

$data | Format-List | Out-String | Write-Host
if ($DryRun) { exit 0 }

$json = $data | ConvertTo-Json
try {
  $r = Invoke-RestMethod -Uri "$Server/api/agent/checkin" -Method Post -ContentType "application/json" `
        -Headers @{ "X-Api-Token" = $Token } -Body ([System.Text.Encoding]::UTF8.GetBytes($json))
  Write-Host "Saved as $($r.tag)  ->  $($r.url)" -ForegroundColor Green
} catch {
  Write-Host "Could not reach the inventory server at $Server : $_" -ForegroundColor Red
  $out = Join-Path $PSScriptRoot "$($env:COMPUTERNAME)-specs.json"
  $json | Set-Content -Encoding UTF8 $out
  Write-Host "Saved details to $out instead."
  exit 1
}
