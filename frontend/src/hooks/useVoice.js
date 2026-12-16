import { useCallback, useEffect, useRef, useState } from 'react'

const PREFERRED_AUDIO_MIME_TYPES = [
  'audio/webm;codecs=opus',
  'audio/webm',
  'audio/ogg;codecs=opus',
  'audio/ogg',
  'audio/mp4',
]

export function selectSupportedAudioMimeType(mediaRecorderCtor = typeof window !== 'undefined' ? window.MediaRecorder : undefined) {
  if (!mediaRecorderCtor || typeof mediaRecorderCtor.isTypeSupported !== 'function') {
    return ''
  }
  for (const candidate of PREFERRED_AUDIO_MIME_TYPES) {
    try {
      if (mediaRecorderCtor.isTypeSupported(candidate)) {
        return candidate
      }
    } catch {
      // Ignore probe error
    }
  }
  return ''
}

export function extensionForAudioMime(mimeType) {
  const base = (mimeType || '').split(';')[0].trim().toLowerCase()
  if (base === 'audio/ogg') return 'ogg'
  if (base === 'audio/mp4' || base === 'audio/m4a') return 'mp4'
  if (base === 'audio/wav' || base === 'audio/x-wav') return 'wav'
  if (base === 'audio/mpeg' || base === 'audio/mp3') return 'mp3'
  return 'webm'
}

function mapMediaErrorMessage(err) {
  const name = err?.name || ''
  if (name === 'NotAllowedError' || name === 'PermissionDeniedError') {
    return 'Microphone permission denied. Please allow microphone access in your browser site settings and try again.'
  }
  if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
    return 'No microphone device was found. Connect a microphone and try again.'
  }
  if (name === 'NotReadableError' || name === 'TrackStartError') {
    return 'Microphone is currently busy or unavailable in another application.'
  }
  if (name === 'SecurityError') {
    return 'Microphone access requires HTTPS or localhost.'
  }
  return err?.message || 'Unable to access microphone.'
}

export function useVoice({ language = 'en-US', rate = 1.0, voiceURI = '', onTranscribeAudio } = {}) {
  const [isListening, setIsListening] = useState(false)
  const [isTranscribing, setIsTranscribing] = useState(false)
  const [recordingSeconds, setRecordingSeconds] = useState(0)
  const [recordingMimeType, setRecordingMimeType] = useState('')
  const [micPermission, setMicPermission] = useState('prompt')
  const [isSpeaking, setIsSpeaking] = useState(false)
  const [speakingMessageId, setSpeakingMessageId] = useState(null)
  const [voiceError, setVoiceError] = useState('')
  const [voices, setVoices] = useState([])

  const mediaRecorderRef = useRef(null)
  const mediaStreamRef = useRef(null)
  const chunksRef = useRef([])
  const timerRef = useRef(null)
  const startingRef = useRef(false)
  const isListeningRef = useRef(false)
  const isTranscribingRef = useRef(false)
  const onTranscriptRef = useRef(null)
  const transcribeFnRef = useRef(onTranscribeAudio)
  const unmountedRef = useRef(false)

  transcribeFnRef.current = onTranscribeAudio

  const isSecureLocalOrHttps =
    typeof window === 'undefined'
      ? false
      : Boolean(
          window.isSecureContext ||
            window.location?.hostname === 'localhost' ||
            window.location?.hostname === '127.0.0.1'
        )

  const recorderSupported =
    typeof window !== 'undefined' &&
    typeof navigator !== 'undefined' &&
    Boolean(navigator.mediaDevices?.getUserMedia) &&
    Boolean(window.MediaRecorder)

  const speechRecognitionSupported = recorderSupported
  const ttsSupported = typeof window !== 'undefined' && Boolean(window.speechSynthesis)

  const cleanupTracksAndTimer = useCallback(() => {
    if (timerRef.current) {
      clearInterval(timerRef.current)
      timerRef.current = null
    }
    if (mediaStreamRef.current) {
      try {
        for (const track of mediaStreamRef.current.getTracks()) {
          track.stop()
        }
      } catch {
        // Ignore cleanup errors
      }
      mediaStreamRef.current = null
    }
  }, [])

  useEffect(() => {
    unmountedRef.current = false
    return () => {
      unmountedRef.current = true
      const rec = mediaRecorderRef.current
      if (rec && rec.state !== 'inactive') {
        try {
          rec.onstop = null
          rec.ondataavailable = null
          rec.onerror = null
          rec.stop()
        } catch {
          // Ignore stop errors on unmount
        }
      }
      mediaRecorderRef.current = null
      cleanupTracksAndTimer()
    }
  }, [cleanupTracksAndTimer])

  useEffect(() => {
    if (!ttsSupported) return
    const loadVoices = () => {
      const list = window.speechSynthesis.getVoices()
      setVoices(list)
    }
    loadVoices()
    window.speechSynthesis.onvoiceschanged = loadVoices
    return () => {
      window.speechSynthesis.onvoiceschanged = null
    }
  }, [ttsSupported])

  const startListening = useCallback(
    async (onTranscript) => {
      if (startingRef.current || isListeningRef.current || isTranscribingRef.current) {
        return
      }
      setVoiceError('')

      if (!isSecureLocalOrHttps) {
        setVoiceError('Voice recording requires HTTPS or localhost.')
        return
      }

      if (!recorderSupported) {
        setVoiceError(
          'Audio recording (MediaRecorder / getUserMedia) is not supported in this browser. Use Microsoft Edge or Google Chrome.'
        )
        return
      }

      startingRef.current = true
      onTranscriptRef.current = onTranscript

      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
        if (unmountedRef.current) {
          stream.getTracks().forEach((t) => t.stop())
          return
        }

        setMicPermission('granted')
        mediaStreamRef.current = stream
        chunksRef.current = []

        const chosenMime = selectSupportedAudioMimeType(window.MediaRecorder)
        const recorder = chosenMime
          ? new window.MediaRecorder(stream, { mimeType: chosenMime })
          : new window.MediaRecorder(stream)

        const resolvedMime = recorder.mimeType || chosenMime || 'audio/webm'
        setRecordingMimeType(resolvedMime)

        recorder.ondataavailable = (event) => {
          if (event?.data && event.data.size > 0) {
            chunksRef.current.push(event.data)
          }
        }

        recorder.onerror = (event) => {
          cleanupTracksAndTimer()
          mediaRecorderRef.current = null
          isListeningRef.current = false
          if (!unmountedRef.current) {
            setIsListening(false)
            setRecordingSeconds(0)
            setVoiceError(
              event?.error?.message || 'Microphone recording failed. Please try again.'
            )
          }
        }

        recorder.onstop = async () => {
          cleanupTracksAndTimer()
          mediaRecorderRef.current = null
          isListeningRef.current = false
          const recordedChunks = chunksRef.current
          chunksRef.current = []

          if (unmountedRef.current) return
          setIsListening(false)
          setRecordingSeconds(0)

          const finalMime = recorder.mimeType || resolvedMime || 'audio/webm'
          const audioBlob = new Blob(recordedChunks, { type: finalMime })

          if (!audioBlob || audioBlob.size === 0) {
            setVoiceError(
              'No audio was captured. Please check your microphone and speak before stopping.'
            )
            return
          }

          if (typeof transcribeFnRef.current !== 'function') {
            setVoiceError('Speech transcription service is not configured.')
            return
          }

          isTranscribingRef.current = true
          setIsTranscribing(true)
          try {
            const ext = extensionForAudioMime(finalMime)
            const transcript = await transcribeFnRef.current(
              audioBlob,
              finalMime,
              `recording.${ext}`
            )
            if (unmountedRef.current) return
            const cleaned = (transcript || '').trim()
            if (!cleaned) {
              setVoiceError(
                'No speech was detected in the recording. Please speak clearly and try again.'
              )
              return
            }
            onTranscriptRef.current?.(cleaned)
          } catch (err) {
            if (!unmountedRef.current) {
              setVoiceError(err?.message || 'Failed to transcribe voice recording.')
            }
          } finally {
            isTranscribingRef.current = false
            if (!unmountedRef.current) {
              setIsTranscribing(false)
            }
          }
        }

        mediaRecorderRef.current = recorder
        isListeningRef.current = true
        setIsListening(true)
        setRecordingSeconds(0)
        timerRef.current = setInterval(() => {
          setRecordingSeconds((s) => s + 1)
        }, 1000)

        recorder.start(250)
      } catch (err) {
        cleanupTracksAndTimer()
        mediaRecorderRef.current = null
        isListeningRef.current = false
        if (!unmountedRef.current) {
          setIsListening(false)
          setRecordingSeconds(0)
          if (err?.name === 'NotAllowedError' || err?.name === 'PermissionDeniedError') {
            setMicPermission('denied')
          } else if (err?.name === 'NotFoundError' || err?.name === 'DevicesNotFoundError') {
            setMicPermission('unavailable')
          }
          setVoiceError(mapMediaErrorMessage(err))
        }
      } finally {
        startingRef.current = false
      }
    },
    [cleanupTracksAndTimer, isSecureLocalOrHttps, recorderSupported]
  )

  const stopListening = useCallback(() => {
    const rec = mediaRecorderRef.current
    if (rec && rec.state !== 'inactive') {
      try {
        rec.stop()
      } catch {
        cleanupTracksAndTimer()
        mediaRecorderRef.current = null
        isListeningRef.current = false
        setIsListening(false)
        setRecordingSeconds(0)
      }
    } else {
      cleanupTracksAndTimer()
      isListeningRef.current = false
      setIsListening(false)
      setRecordingSeconds(0)
    }
  }, [cleanupTracksAndTimer])

  const speak = useCallback(
    (text, messageId = null) => {
      setVoiceError('')
      if (!ttsSupported) {
        setVoiceError('Text-to-speech is not supported in this browser.')
        return
      }

      window.speechSynthesis.cancel()

      if (speakingMessageId && speakingMessageId === messageId && isSpeaking) {
        setIsSpeaking(false)
        setSpeakingMessageId(null)
        return
      }

      const cleanText = (text || '')
        .replace(/```[\s\S]*?```/g, ' code block omitted. ')
        .replace(/`([^`]+)`/g, '$1')
        .replace(/[#*_~>\[\]()]/g, ' ')
        .replace(/\s+/g, ' ')
        .trim()

      if (!cleanText) return

      const utterance = new SpeechSynthesisUtterance(cleanText)
      utterance.lang = language
      utterance.rate = rate
      if (voiceURI) {
        const chosen = voices.find((v) => v.voiceURI === voiceURI)
        if (chosen) utterance.voice = chosen
      }

      utterance.onstart = () => {
        setIsSpeaking(true)
        setSpeakingMessageId(messageId)
      }
      utterance.onend = () => {
        setIsSpeaking(false)
        setSpeakingMessageId(null)
      }
      utterance.onerror = () => {
        setIsSpeaking(false)
        setSpeakingMessageId(null)
      }

      window.speechSynthesis.speak(utterance)
    },
    [isSpeaking, language, rate, speakingMessageId, ttsSupported, voiceURI, voices]
  )

  const stopSpeaking = useCallback(() => {
    if (ttsSupported) {
      window.speechSynthesis.cancel()
    }
    setIsSpeaking(false)
    setSpeakingMessageId(null)
  }, [ttsSupported])

  return {
    isListening,
    isRecording: isListening,
    isTranscribing,
    recordingSeconds,
    recordingMimeType,
    micPermission,
    isSpeaking,
    speakingMessageId,
    voiceError,
    setVoiceError,
    voices,
    recorderSupported,
    speechRecognitionSupported,
    ttsSupported,
    startListening,
    startRecording: startListening,
    stopListening,
    stopRecording: stopListening,
    speak,
    stopSpeaking,
  }
}
