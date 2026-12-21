// wl-tap: captures everything this Mac plays (all apps, AirPlay received from an iPhone, the browser...)
// with a Core Audio process tap (macOS 14.2+) and writes it to stdout for Wavelength.
//
// stdout: one ASCII line "<sample rate> <channels>\n", then interleaved little-endian float32 frames.
// stderr: plain-word problems, one per line.
// Options: --mute   silence this Mac's speakers while capturing (the tap still hears the sound).
//
// The tap and its aggregate device are private to this process, so macOS removes them when it exits.
// The first run asks for "System Audio Recording" permission.

import AudioToolbox
import CoreAudio
import Foundation

func fail(_ message: String, _ status: OSStatus = 0) -> Never {
    FileHandle.standardError.write(((status == 0 ? message : "\(message) (OSStatus \(status))") + "\n").data(using: .utf8)!)
    exit(1)
}

func property<T>(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector, _ value: inout T) -> OSStatus {
    var address = AudioObjectPropertyAddress(mSelector: selector, mScope: kAudioObjectPropertyScopeGlobal,
                                             mElement: kAudioObjectPropertyElementMain)
    var size = UInt32(MemoryLayout<T>.size)
    return AudioObjectGetPropertyData(object, &address, 0, nil, &size, &value)
}

let mute = CommandLine.arguments.contains("--mute")

// 1. A tap on every process's output (no exclusions), mixed down to stereo.
let tap = CATapDescription(stereoGlobalTapButExcludeProcesses: [])
tap.uuid = UUID()
tap.isPrivate = true
tap.muteBehavior = mute ? .mutedWhenTapped : .unmuted
var tapID = AudioObjectID(kAudioObjectUnknown)
var status = AudioHardwareCreateProcessTap(tap, &tapID)
if status != noErr { fail("Couldn't create the system audio tap. macOS 14.2 or newer is needed.", status) }

var format = AudioStreamBasicDescription()
status = property(tapID, kAudioTapPropertyFormat, &format)
if status != noErr { fail("Couldn't read the tap's audio format.", status) }
let channels = Int(format.mChannelsPerFrame)
let interleaved = format.mFormatFlags & kAudioFormatFlagIsNonInterleaved == 0
if format.mFormatFlags & kAudioFormatFlagIsFloat == 0 || format.mBitsPerChannel != 32 {
    fail("Unexpected tap format: \(format.mBitsPerChannel)-bit, flags \(format.mFormatFlags).")
}

// 2. A private aggregate device around the default output, with the tap as its input.
var outputID = AudioObjectID(kAudioObjectUnknown)
status = property(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultSystemOutputDevice, &outputID)
if status != noErr { fail("Couldn't find this Mac's output device.", status) }
var outputUID: CFString = "" as CFString
status = property(outputID, kAudioDevicePropertyDeviceUID, &outputUID)
if status != noErr { fail("Couldn't read the output device's ID.", status) }

let aggregate: [String: Any] = [
    kAudioAggregateDeviceNameKey: "Wavelength capture",
    kAudioAggregateDeviceUIDKey: "wavelength-tap-" + UUID().uuidString,
    kAudioAggregateDeviceMainSubDeviceKey: outputUID as String,
    kAudioAggregateDeviceIsPrivateKey: true,
    kAudioAggregateDeviceIsStackedKey: false,
    kAudioAggregateDeviceTapAutoStartKey: true,
    kAudioAggregateDeviceSubDeviceListKey: [[kAudioSubDeviceUIDKey: outputUID as String]],
    kAudioAggregateDeviceTapListKey: [[kAudioSubTapDriftCompensationKey: true,
                                       kAudioSubTapUIDKey: tap.uuid.uuidString]],
]
var deviceID = AudioObjectID(kAudioObjectUnknown)
status = AudioHardwareCreateAggregateDevice(aggregate as CFDictionary, &deviceID)
if status != noErr { fail("Couldn't create the capture device.", status) }

// 3. Copy each block out of the real-time thread and write it on a serial queue.
let out = FileHandle.standardOutput
out.write("\(Int(format.mSampleRate)) \(channels)\n".data(using: .ascii)!)
let writer = DispatchQueue(label: "wl-tap.writer")
signal(SIGPIPE, SIG_IGN)

var procID: AudioDeviceIOProcID?
status = AudioDeviceCreateIOProcIDWithBlock(&procID, deviceID, nil) { _, input, _, _, _ in
    let buffers = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: input))
    guard buffers.count > 0, let first = buffers[0].mData else { return }
    var data: Data
    if interleaved || buffers.count == 1 {
        data = Data(bytes: first, count: Int(buffers[0].mDataByteSize))
    } else {
        // One buffer per channel: interleave them.
        let frames = Int(buffers[0].mDataByteSize) / 4
        data = Data(count: frames * buffers.count * 4)
        data.withUnsafeMutableBytes { raw in
            let dst = raw.bindMemory(to: Float32.self)
            for (c, buffer) in buffers.enumerated() {
                guard let src = buffer.mData?.assumingMemoryBound(to: Float32.self) else { continue }
                for f in 0..<frames { dst[f * buffers.count + c] = src[f] }
            }
        }
    }
    writer.async {
        do { try out.write(contentsOf: data) } catch { exit(0) }    // Wavelength closed the pipe: we're done
    }
}
if status != noErr { fail("Couldn't start reading the capture device.", status) }
status = AudioDeviceStart(deviceID, procID)
if status != noErr { fail("Couldn't start capturing. Allow System Audio Recording for Wavelength in System Settings > Privacy & Security.", status) }

// Exit when Wavelength closes stdin or sends SIGTERM; macOS removes the private tap and device with us.
for sig in [SIGTERM, SIGINT] {
    signal(sig, SIG_IGN)
    let source = DispatchSource.makeSignalSource(signal: sig, queue: .main)
    source.setEventHandler { exit(0) }
    source.resume()
    _ = Unmanaged.passRetained(source)
}
DispatchQueue.global().async {
    while FileHandle.standardInput.availableData.count > 0 {}
    exit(0)
}
dispatchMain()
