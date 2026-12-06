package com.eightdrops.app

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.NoiseSuppressor
import android.os.SystemClock
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString
import org.json.JSONObject
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import kotlin.math.sqrt

/**
 * One live voice call to the 8Drops server.
 * Mic: 16 kHz mono PCM16, sent as binary WebSocket frames (100 ms chunks).
 * Speaker: the agent's 24 kHz mono PCM16 audio.
 * JSON messages (captions, tool calls, confirm_needed, confirm_result, ...) go to [onEvent].
 */
class VoiceClient(
    context: Context,
    private val onEvent: (JSONObject) -> Unit,
    private val onClosed: (String) -> Unit,
) {
    private val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
    private val http = OkHttpClient.Builder()
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .build()
    private var ws: WebSocket? = null
    private var recorder: AudioRecord? = null
    private var track: AudioTrack? = null
    private val playQueue = LinkedBlockingQueue<ByteArray>()

    @Volatile private var running = false
    @Volatile private var playEndAt = 0L

    /** While a confirmation code is waiting, the mic pauses whenever the agent is speaking. */
    @Volatile var confirmPending = false

    fun start(url: String) {
        if (running) return
        running = true
        ws = http.newWebSocket(Request.Builder().url(url).build(), object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                onEvent(JSONObject().put("type", "open"))
                try {
                    startAudio()
                } catch (e: Exception) {
                    onEvent(JSONObject().put("type", "error").put("message", "Audio: ${e.message}"))
                }
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                val m = try { JSONObject(text) } catch (e: Exception) { return }
                if (m.optString("type") == "interrupted") clearPlayback()
                onEvent(m)
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                enqueue(bytes.toByteArray())
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                stopAudio()
                onClosed("Call ended")
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                stopAudio()
                onClosed("Connection error: ${t.message}")
            }
        })
    }

    fun sendText(text: String) {
        ws?.send(JSONObject().put("type", "text").put("text", text).toString())
    }

    fun stop() {
        ws?.close(1000, "bye")
        ws = null
        stopAudio()
    }

    @SuppressLint("MissingPermission") // the activity asks for RECORD_AUDIO before starting a call
    @Suppress("DEPRECATION")
    private fun startAudio() {
        audioManager.mode = AudioManager.MODE_IN_COMMUNICATION
        audioManager.isSpeakerphoneOn = true

        val inMin = AudioRecord.getMinBufferSize(16000, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val rec = AudioRecord(
            MediaRecorder.AudioSource.VOICE_COMMUNICATION, 16000,
            AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, maxOf(inMin, 6400)
        )
        if (AcousticEchoCanceler.isAvailable()) AcousticEchoCanceler.create(rec.audioSessionId)?.setEnabled(true)
        if (NoiseSuppressor.isAvailable()) NoiseSuppressor.create(rec.audioSessionId)?.setEnabled(true)
        recorder = rec

        val outMin = AudioTrack.getMinBufferSize(24000, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val tr = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build()
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setSampleRate(24000)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .build()
            )
            .setBufferSizeInBytes(maxOf(outMin, 9600))
            .setTransferMode(AudioTrack.MODE_STREAM)
            .build()
        track = tr
        tr.play()
        rec.startRecording()
        Thread({ captureLoop(rec) }, "8drops-mic").start()
        Thread({ playLoop(tr) }, "8drops-speaker").start()
    }

    private fun captureLoop(rec: AudioRecord) {
        val buf = ByteArray(3200) // 100 ms at 16 kHz, 16-bit mono
        var speaking = false
        var quiet = 0
        while (running) {
            val n = try { rec.read(buf, 0, buf.size) } catch (e: Exception) { -1 }
            if (n <= 0) continue
            if (confirmPending && SystemClock.elapsedRealtime() < playEndAt + 400) continue
            var sum = 0.0
            var i = 0
            while (i + 1 < n) {
                val sample = ((buf[i + 1].toInt() shl 8) or (buf[i].toInt() and 0xff)).toShort()
                val s = sample / 32768.0
                sum += s * s
                i += 2
            }
            val rms = sqrt(sum / (n / 2))
            if (rms > 0.02) {
                speaking = true
                quiet = 0
            } else if (speaking) {
                quiet += 1
                if (quiet >= 5) { // about 500 ms of quiet after speech: mark end of turn (latency)
                    speaking = false
                    quiet = 0
                    ws?.send("{\"type\":\"user_speech_end\"}")
                }
            }
            ws?.send(buf.toByteString(0, n))
        }
    }

    private fun playLoop(tr: AudioTrack) {
        while (running) {
            val chunk = playQueue.poll(200, TimeUnit.MILLISECONDS) ?: continue
            try { tr.write(chunk, 0, chunk.size) } catch (e: Exception) { }
        }
    }

    private fun enqueue(bytes: ByteArray) {
        val now = SystemClock.elapsedRealtime()
        playEndAt = maxOf(playEndAt, now) + bytes.size / 48 // 24 kHz x 2 bytes = 48 bytes per ms
        playQueue.offer(bytes)
    }

    private fun clearPlayback() {
        playQueue.clear()
        playEndAt = 0
        try {
            track?.pause()
            track?.flush()
            track?.play()
        } catch (e: Exception) { }
    }

    @Suppress("DEPRECATION")
    private fun stopAudio() {
        running = false
        try { recorder?.stop() } catch (e: Exception) { }
        try { recorder?.release() } catch (e: Exception) { }
        try { track?.stop() } catch (e: Exception) { }
        try { track?.release() } catch (e: Exception) { }
        recorder = null
        track = null
        playQueue.clear()
        try {
            audioManager.isSpeakerphoneOn = false
            audioManager.mode = AudioManager.MODE_NORMAL
        } catch (e: Exception) { }
    }
}
