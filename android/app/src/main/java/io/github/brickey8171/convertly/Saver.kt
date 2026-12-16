package io.github.brickey8171.convertly

import android.content.ContentValues
import android.content.Context
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.webkit.MimeTypeMap
import java.io.File
import java.io.IOException

/** Copies finished files into the public Downloads/Convertly folder. */
object Saver {
    private const val FOLDER = "Convertly"

    fun mimeFor(name: String, fallback: String? = null): String =
        fallback?.takeIf { it.isNotBlank() }
            ?: MimeTypeMap.getSingleton().getMimeTypeFromExtension(name.substringAfterLast('.', "").lowercase())
            ?: "application/octet-stream"

    /** Returns a human-readable location, e.g. "Downloads/Convertly". */
    fun save(ctx: Context, src: File, name: String, mime: String?): String {
        val type = mimeFor(name, mime)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val resolver = ctx.contentResolver
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, name)
                put(MediaStore.Downloads.MIME_TYPE, type)
                put(MediaStore.Downloads.RELATIVE_PATH, "${Environment.DIRECTORY_DOWNLOADS}/$FOLDER")
                put(MediaStore.Downloads.IS_PENDING, 1)
            }
            val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                ?: throw IOException("Couldn't create the file in Downloads")
            try {
                resolver.openOutputStream(uri)?.use { out -> src.inputStream().use { it.copyTo(out) } }
                    ?: throw IOException("Couldn't write the file")
                values.clear()
                values.put(MediaStore.Downloads.IS_PENDING, 0)
                resolver.update(uri, values, null, null)
            } catch (e: Exception) {
                resolver.delete(uri, null, null)
                throw e
            }
            return "Downloads/$FOLDER"
        } else {
            // Android 7–9: app folder, no storage permission needed
            val dir = File(ctx.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS), FOLDER).apply { mkdirs() }
            var target = File(dir, name)
            var n = 1
            while (target.exists()) {
                target = File(dir, "${name.substringBeforeLast('.')} ($n).${name.substringAfterLast('.')}")
                n++
            }
            src.copyTo(target)
            return "Android/data/${ctx.packageName}/files/Download/$FOLDER"
        }
    }
}
