package io.github.brickey8171.convertly

import android.app.Application

class App : Application() {
    override fun onCreate() {
        super.onCreate()
        Downloader.init(this)
    }
}
