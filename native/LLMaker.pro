QT += widgets network
CONFIG += c++17 release
CONFIG -= debug debug_and_release
TARGET = LLMaker
DESTDIR = ..
SOURCES += $$PWD/main.cpp
DEFINES += NOMINMAX WIN32_LEAN_AND_MEAN
LIBS += -lkernel32
