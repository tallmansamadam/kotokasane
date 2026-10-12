# Synthesize Japanese sentences to WAV files with the Windows speech engine (used by test_audio_sync).
param([string]$Out)
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$v = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -eq 'ja-JP' } | Select-Object -First 1
if ($v) { $s.SelectVoice($v.VoiceInfo.Name) }
$lines = Get-Content -Encoding UTF8 (Join-Path $Out 'lines.txt')
$i = 0
foreach ($l in $lines) {
  $s.SetOutputToWaveFile((Join-Path $Out ("{0:d3}.wav" -f $i)))
  $s.Speak($l); $i++
}
$s.SetOutputToNull()
