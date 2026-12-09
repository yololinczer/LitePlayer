/* Diagnostic component observation; no grant, output or qualification authority. */
#define _POSIX_C_SOURCE 200809L
#include <libavformat/avformat.h>
#include <libavcodec/avcodec.h>
#include <libswresample/swresample.h>
#include <libavutil/mem.h>
#include <fcntl.h>
#include <inttypes.h>
#include <malloc.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>
void r1_phase(unsigned); void r1_report(void);
static int fd;static int64_t length;
static int rd(void *o,uint8_t *b,int n){(void)o;ssize_t k=read(fd,b,n);return k<0?AVERROR(EIO):k?(int)k:AVERROR_EOF;}
static int64_t sk(void *o,int64_t n,int w){(void)o;if(w==AVSEEK_SIZE)return length;off_t p=lseek(fd,n,w&~AVSEEK_FORCE);return p<0?AVERROR(EIO):p;}
static size_t live(void){struct mallinfo2 m=mallinfo2();return m.uordblks+m.hblkhd;}
int main(int argc,char **argv){
 if(argc!=2)return 2;fd=open(argv[1],O_RDONLY);if(fd<0)return 3;struct stat st;if(fstat(fd,&st))return 4;length=st.st_size;
 av_log_set_level(AV_LOG_ERROR);size_t baseline=live();r1_phase(1);
 AVFormatContext *in=avformat_alloc_context();AVIOContext *io=avio_alloc_context(av_malloc(32768),32768,0,NULL,rd,NULL,sk);if(!in||!io)return 5;io->seekable=AVIO_SEEKABLE_NORMAL;in->pb=io;in->flags|=AVFMT_FLAG_CUSTOM_IO;
 AVDictionary *opts=NULL;av_dict_set(&opts,"protocol_whitelist","",0);av_dict_set(&opts,"max_streams","256",0);
 r1_phase(2);int opened=avformat_open_input(&in,NULL,NULL,&opts);if(opened<0)return 6;
 r1_phase(3);int info=avformat_find_stream_info(in,NULL);if(info<0)return 7;int idx=av_find_best_stream(in,AVMEDIA_TYPE_AUDIO,-1,-1,NULL,0);if(idx<0)return 8;
 r1_phase(4);AVCodecContext *d=avcodec_alloc_context3(avcodec_find_decoder(in->streams[idx]->codecpar->codec_id));if(!d)return 9;avcodec_parameters_to_context(d,in->streams[idx]->codecpar);d->thread_count=1;d->thread_type=0;if(avcodec_open2(d,d->codec,NULL)<0)return 10;
 AVPacket *p=av_packet_alloc();AVFrame *f=av_frame_alloc();SwrContext *swr=NULL;uint64_t samples=0,frames=0;float output[2*4096];int eof=0;
 r1_phase(5);while(!eof){int ret=av_read_frame(in,p);if(ret<0){avcodec_send_packet(d,NULL);eof=1;}else{if(p->stream_index!=idx){av_packet_unref(p);continue;}if(avcodec_send_packet(d,p)<0)return 11;av_packet_unref(p);}
 while(avcodec_receive_frame(d,f)>=0){samples+=f->nb_samples;frames++;if(!swr){AVChannelLayout stereo=AV_CHANNEL_LAYOUT_STEREO;if(swr_alloc_set_opts2(&swr,&stereo,AV_SAMPLE_FMT_FLT,48000,&f->ch_layout,f->format,f->sample_rate,0,NULL)<0||swr_init(swr)<0)return 12;}
 for(int at=0;at<f->nb_samples;at+=2048){int n=f->nb_samples-at;if(n>2048)n=2048;const uint8_t *src[8];int bytes=av_get_bytes_per_sample(f->format);int planar=av_sample_fmt_is_planar(f->format);for(int c=0;c<(planar?f->ch_layout.nb_channels:1);c++)src[c]=f->extended_data[c]+at*bytes*(planar?1:f->ch_layout.nb_channels);uint8_t *dst=(uint8_t*)output;if(swr_convert(swr,&dst,4096,src,n)<0)return 13;}
 av_frame_unref(f);}}
 r1_phase(6);uint8_t *dst=(uint8_t*)output;while(swr_convert(swr,&dst,4096,NULL,0)>0){}
 r1_phase(7);swr_free(&swr);av_frame_free(&f);av_packet_free(&p);avcodec_free_context(&d);avformat_close_input(&in);av_dict_free(&opts);av_freep(&io->buffer);avio_context_free(&io);close(fd);size_t after=live();r1_phase(0);
 printf("{\"baseline\":%zu,\"after_close\":%zu,\"source_samples\":%"PRIu64",\"decoded_frames\":%"PRIu64",",baseline,after,samples,frames);r1_report();printf("}\n");return 0;
}
