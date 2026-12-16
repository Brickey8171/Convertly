package io.github.brickey8171.convertly

import android.content.Context
import com.yausername.ffmpeg.FFmpeg
import com.yausername.youtubedl_android.YoutubeDL
import com.yausername.youtubedl_android.YoutubeDLRequest
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.io.File

/** Runs yt-dlp + FFmpeg on the phone itself (no server needed). */
object Downloader {
    interface Listener {
        fun progress(id: String, fraction: Float, message: String)
        fun done(id: String, fileName: String, location: String)
        fun error(id: String, message: String)
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val updateLock = Mutex()
    private lateinit var ready: Deferred<Throwable?>
    private const val UPDATE_EVERY_MS = 12 * 60 * 60 * 1000L

    fun init(app: Context) {
        ready = scope.async {
            try {
                YoutubeDL.getInstance().init(app)
                FFmpeg.getInstance().init(app)
                null
            } catch (t: Throwable) {
                t
            }
        }
        scope.launch { if (ready.await() == null) updateIfDue(app) }
    }

    /** YouTube changes often, so keep yt-dlp fresh (checked at most twice a day). */
    private suspend fun updateIfDue(ctx: Context) = updateLock.withLock {
        val prefs = ctx.getSharedPreferences("convertly", Context.MODE_PRIVATE)
        if (System.currentTimeMillis() - prefs.getLong("ytdlpUpdated", 0) < UPDATE_EVERY_MS) return@withLock
        try {
            YoutubeDL.getInstance().updateYoutubeDL(ctx, YoutubeDL.UpdateChannel.STABLE)
            prefs.edit().putLong("ytdlpUpdated", System.currentTimeMillis()).apply()
        } catch (_: Throwable) {
            // offline or GitHub unreachable: try again next start
        }
    }

    fun cancel(id: String) {
        try { YoutubeDL.getInstance().destroyProcessById(id) } catch (_: Throwable) {}
    }

    fun start(ctx: Context, id: String, url: String, format: String, quality: String, l: Listener) {
        scope.launch {
            ready.await()?.let {
                l.error(id, "The downloader couldn't start: ${it.message}")
                return@launch
            }
            updateLock.withLock { } // wait if an update is running right now
            val dir = File(ctx.cacheDir, "ytdl/$id").apply { deleteRecursively(); mkdirs() }
            try {
                l.progress(id, -1f, "Reading link…")
                val req = YoutubeDLRequest(url).apply {
                    addOption("--no-playlist")
                    addOption("--no-mtime")
                    addOption("--embed-metadata")
                    addOption("-o", File(dir, "%(title).150B.%(ext)s").absolutePath)
                    if (format == "mp3") {
                        addOption("-f", "bestaudio/best")
                        addOption("-x")
                        addOption("--audio-format", "mp3")
                        addOption("--audio-quality", "192K")
                    } else {
                        val h = if (quality == "best" || quality.toIntOrNull() == null) "" else "[height<=$quality]"
                        addOption("-f", "bv*$h[vcodec^=avc1]+ba[ext=m4a]/bv*$h[ext=mp4]+ba[ext=m4a]/bv*$h+ba/b$h/b")
                        addOption("--merge-output-format", "mp4")
                        addOption("--remux-video", "mp4")
                    }
                }
                var last = 0L
                YoutubeDL.getInstance().execute(req, id) { percent, _, line ->
                    val now = System.currentTimeMillis()
                    val converting = line.contains("[ExtractAudio]") || line.contains("[Merger]") ||
                        line.contains("[VideoRemuxer]") || line.contains("[Metadata]")
                    if (converting || now - last > 300) {
                        last = now
                        if (converting) l.progress(id, -1f, "Converting…")
                        else if (percent > 0f) l.progress(id, percent / 100f, "Downloading… ${percent.toInt()}%")
                    }
                }
                val out = dir.listFiles()
                    ?.filter { it.isFile && it.extension.equals(format, ignoreCase = true) }
                    ?.maxByOrNull { it.length() }
                    ?: throw IllegalStateException("The download finished but no $format file was produced.")
                l.progress(id, 1f, "Saving…")
                val where = Saver.save(ctx, out, out.name, null)
                l.done(id, out.name, where)
            } catch (e: YoutubeDL.CanceledException) {
                l.error(id, "Canceled")
            } catch (e: Throwable) {
                l.error(id, cleanError(e))
            } finally {
                dir.deleteRecursively()
            }
        }
    }

    private fun cleanError(e: Throwable): String {
        val text = (e.message ?: e.toString())
        val err = text.lines().lastOrNull { it.contains("ERROR:") } ?: text.lines().firstOrNull { it.isNotBlank() } ?: "Download failed"
        return err.substringAfter("ERROR: ").take(300)
    }
}
